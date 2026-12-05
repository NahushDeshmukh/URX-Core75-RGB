"""STAGE 1: the first controlled RGB write. Key A only: #FF0000 -> #00FFAA (bytes 135-137 of the 384-byte buffer).

    python -I src/live_stage1.py --baseline backups/rgb_backup_<stage0>.json          # DRY: prints the plan, sends nothing
    python -I src/live_stage1.py --baseline backups/rgb_backup_<stage0>.json --live   # live (needs the user's approval)

PREPARED FOR REVIEW. NOT RUN AGAINST HARDWARE. Do not run it without the user's explicit approval.

What it does, in order (every step needs its own typed `SEND <digest>`; the first typed answer is `HUB CLOSED`):
  1. load the approved baseline (the Stage 0 backup) and REFUSE unless A in it is FF0000
  2. build the target buffer = baseline with ONLY bytes 135-137 replaced by 00 FF AA, and audit the planned AA 23 packets
  3. open MI_01 only; check no stale input (bounded)
  4. READ  (AA 10, AA 14 x2, AA 22 x7, AA 11)  -> fresh buffer + settings block
  5. ABORT unless fresh A == FF0000, the fresh 384 bytes == the approved baseline, and the settings block == baseline
  6. save a FRESH backup (backups/rgb_backup_<time>.json) BEFORE any state-changing command
  7. WRITE (AA 10, AA 14 x2, AA 23 x7, AA 11): the exact group HUB used; the two AA 14 replies must equal the read
     before the first AA 23 is sent; each AA 23 reply must echo its payload
  8. VERIFY read-back (same 11 read packets): buffer must equal the target exactly, settings block unchanged
  9. close the device (always, in `finally`)

Commands this script can send (allow-list enforced by the transport BEFORE hid.write): AA 10, AA 11, AA 14, AA 22, AA 23.
It cannot send AA 15 (or any other command): no AA 15 builder is imported, and the transport refuses it.
No retries, no loops, no automatic recovery write: the first anomaly stops everything (cap: 33 packets = 11 + 11 + 11).
There is no option to choose another key or colour: the target is fixed by the constants below.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.controller import (ExperimentAborted, Step, build_modified, read_state_step, render_plan,  # noqa: E402
                            save_backup, typed_confirmation, write_rgb_step)
from src.hid_device import Mi01Transport, TransportError  # noqa: E402
from src.key_mapping import lookup  # noqa: E402
from src.live_stage0 import _say, format_diag  # noqa: E402
from src.protocol import (CMD_BEGIN, CMD_END, CMD_READ_RGB, CMD_READ_SETTINGS, CMD_WRITE_RGB, ProtocolError,  # noqa: E402
                          RGB_LAYOUT, rgb_payload, settings_payload, validate_step)
from src.rgb_buffer import RgbBuffer  # noqa: E402

TARGET_KEY = "A"
TARGET_OFFSET = 135                                   # bytes 135, 136, 137
EXPECTED_CURRENT = (0xFF, 0x00, 0x00)
TARGET_COLOR = (0x00, 0xFF, 0xAA)
# Approved by the user's review (fixed constants; changing any of them means the plan was NOT reviewed):
APPROVED_BASELINE_SHA256 = "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"   # Stage 0 backup file, raw bytes
APPROVED_READ_DIGEST = "744db02f"                      # AA 10, AA 14 x2, AA 22 x7, AA 11 (also the VERIFY group)
APPROVED_WRITE_DIGEST = "7deefd99"                     # AA 10, AA 14 x2, AA 23 x7 (A -> 00FFAA), AA 11
APPROVED_VERIFY_DIGEST = "744db02f"
STAGE1_ALLOWED = frozenset({CMD_BEGIN, CMD_END, CMD_READ_SETTINGS, CMD_READ_RGB, CMD_WRITE_RGB})   # NO AA 15
STAGE1_PACKETS = 33
BACKUP_DIR = ROOT / "backups"
WRITE_SEQUENCE = [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]


class Stage1Abort(RuntimeError):
    """A precondition or a verification failed. Nothing further is sent."""


@dataclass
class State:
    phase: str = "init"       # init -> reading -> backed_up -> writing -> written -> verifying -> done
    backup: Path | None = None
    fresh: RgbBuffer | None = None
    verified: bool | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Plan:
    baseline: RgbBuffer
    settings: bytes
    new: RgbBuffer
    read: Step
    write: Step
    verify: Step


# ------------------------------------------------------------------ planning and audits (pure, offline)
def load_baseline(path: Path) -> tuple[RgbBuffer, bytes]:
    """The raw bytes of the file must hash to the approved Stage 0 baseline BEFORE anything in it is trusted. This pins
    every byte of the RGB buffer, the settings block and the file text; any difference is refused here, offline, before
    a HID device could be opened."""
    raw = Path(path).read_bytes()                                    # 'rb': the baseline is never modified
    got = hashlib.sha256(raw).hexdigest()
    if got != APPROVED_BASELINE_SHA256:
        raise Stage1Abort(f"baseline file SHA-256 {got} != approved Stage 0 baseline {APPROVED_BASELINE_SHA256}")
    d = json.loads(raw.decode("utf-8"))
    rgb = RgbBuffer(bytes.fromhex(d["rgb_hex"]))
    blob = bytes.fromhex(d["settings_hex"])
    if len(blob) != 64:
        raise Stage1Abort(f"baseline settings block is {len(blob)} bytes, expected 64")
    cur = tuple(rgb.data[TARGET_OFFSET:TARGET_OFFSET + 3])
    if cur != EXPECTED_CURRENT:
        raise Stage1Abort(f"baseline has A = #{bytes(cur).hex().upper()}, expected #{bytes(EXPECTED_CURRENT).hex().upper()}")
    return rgb, blob


def assert_only_a_changes(old: RgbBuffer, new: RgbBuffer) -> None:
    """The target buffer differs from the old one in bytes 135-137 and nowhere else; the new bytes are the target."""
    diff = [i for i in range(len(old.data)) if old.data[i] != new.data[i]]
    if diff != [TARGET_OFFSET, TARGET_OFFSET + 1, TARGET_OFFSET + 2]:
        raise Stage1Abort(f"target buffer would change bytes {diff}, expected only [135, 136, 137]")
    if tuple(new.data[TARGET_OFFSET:TARGET_OFFSET + 3]) != TARGET_COLOR:
        raise Stage1Abort("target bytes are not the approved colour")


def audit_write_step(step: Step, base: RgbBuffer, new: RgbBuffer) -> None:
    """Independent check of the exact packets that would carry the write."""
    validate_step("write_rgb", step.packets, STAGE1_ALLOWED)
    cmds = [p[1] for p in step.packets]
    if cmds != WRITE_SEQUENCE:
        raise Stage1Abort(f"write group commands {[hex(c) for c in cmds]} != {[hex(c) for c in WRITE_SEQUENCE]}")
    if 0x15 in cmds:
        raise Stage1Abort("AA 15 must never be part of Stage 1")
    sent = rgb_payload(step.packets[3:10])
    if sent != new.data:
        raise Stage1Abort("AA 23 payload differs from the target buffer")
    diff = [i for i in range(len(sent)) if sent[i] != base.data[i]]
    if diff != [TARGET_OFFSET, TARGET_OFFSET + 1, TARGET_OFFSET + 2]:
        raise Stage1Abort(f"AA 23 payload differs from the baseline at {diff}, expected only [135, 136, 137]")


def build_plan(baseline: RgbBuffer, settings: bytes) -> Plan:
    key = lookup(TARGET_KEY)                          # refuses anything not confirmed; A is confirmed (evidence recorded)
    if key.offset != TARGET_OFFSET:
        raise Stage1Abort(f"key_mapping says A is at offset {key.offset}, expected {TARGET_OFFSET}")
    new = build_modified(baseline, key.led, TARGET_COLOR)
    assert_only_a_changes(baseline, new)
    write = write_rgb_step(new, "STAGE 1.3: WRITE RGB buffer (A -> #00FFAA only)")
    audit_write_step(write, baseline, new)
    plan = Plan(baseline, settings, new,
                read_state_step("STAGE 1.1: READ current state (fresh, read-only)"), write,
                read_state_step("STAGE 1.4: VERIFY read-back (read-only)"))
    # Pin the digests the user approved (constants, NOT derived from the loaded data). Checked during plan construction,
    # i.e. before any device is opened; a mismatch means the packets are not the ones that were reviewed.
    for name, got, want in (("READ", plan.read.digest, APPROVED_READ_DIGEST),
                            ("WRITE", plan.write.digest, APPROVED_WRITE_DIGEST),
                            ("VERIFY", plan.verify.digest, APPROVED_VERIFY_DIGEST)):
        if got != want:
            raise Stage1Abort(f"planned {name} digest {got} != approved {want}: refusing, nothing sent")
    return plan


def format_comparison(base: RgbBuffer, new: RgbBuffer) -> str:
    lines = ["Before / after (the only difference):",
             f"  A  offset {TARGET_OFFSET} (LED {TARGET_OFFSET // 3}): #{bytes(base.data[135:138]).hex().upper()} -> "
             f"#{bytes(new.data[135:138]).hex().upper()}",
             "  bytes changed: 3 (135, 136, 137)   bytes identical: 381",
             "  AA 23 chunks (offset, length): "]
    for off, ln in RGB_LAYOUT:
        touched = off <= TARGET_OFFSET < off + ln
        same = base.data[off:off + ln] == new.data[off:off + ln]
        lines.append(f"    ({off:3d},{ln}) bytes {off}-{off + ln - 1}: "
                     f"{'CONTAINS the A change' if touched else 'identical to baseline' if same else 'DIFFERS (unexpected)'}")
    return "\n".join(lines)


def format_plan(plan: Plan) -> str:
    return "\n".join([
        "STAGE 1 PLAN (A only: #FF0000 -> #00FFAA). NOTHING IS SENT IN THIS OUTPUT.",
        f"Digests: READ {plan.read.digest}   WRITE {plan.write.digest}   VERIFY {plan.verify.digest}",
        "Commands this script can send: AA 10, AA 11, AA 14, AA 22, AA 23. AA 15 and everything else are refused.",
        "Packet budget: 11 read + 11 write + 11 verify = 33. No retries, no recovery writes.", "",
        format_comparison(plan.baseline, plan.new), "",
        render_plan([plan.read, plan.write, plan.verify])])


# ------------------------------------------------------------------ execution (fake transports in tests until approved)
def make_transport(hid_module=None) -> Mi01Transport:
    return Mi01Transport(hid_module=hid_module, max_packets=STAGE1_PACKETS, allowed=STAGE1_ALLOWED)


def _run_group(transport: Mi01Transport, step: Step, out) -> list[bytes]:
    replies = []
    for i, pkt in enumerate(step.packets, 1):
        out(f"  sending {i:02d}/{len(step.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
    return replies


def run_stage1(transport: Mi01Transport, baseline_path: Path, backup_dir: Path, confirm, state: State | None = None,
               out=_say) -> State:
    st = state if state is not None else State()
    base, blob = load_baseline(baseline_path)
    plan = build_plan(base, blob)
    out(f"Plan digests: READ {plan.read.digest}  WRITE {plan.write.digest}  VERIFY {plan.verify.digest}")

    if transport.drain_stale():
        raise Stage1Abort("input reports were already pending: another program may be using the keyboard")

    # 1. fresh read (read-only)
    st.phase = "reading"
    if not confirm(plan.read):
        raise ExperimentAborted("read step not confirmed")
    r = _run_group(transport, plan.read, out)
    fresh_settings = settings_payload(r[1:3])
    fresh = RgbBuffer(rgb_payload(r[3:10]))
    st.fresh = fresh

    # 2. preconditions on the FRESH state: nothing is written unless all hold
    cur = tuple(fresh.data[TARGET_OFFSET:TARGET_OFFSET + 3])
    if cur != EXPECTED_CURRENT:
        raise Stage1Abort(f"A currently reads #{bytes(cur).hex().upper()}, expected #{bytes(EXPECTED_CURRENT).hex().upper()}: aborting, nothing written")
    if fresh.data != base.data:
        changed = base.changed_leds(fresh)
        raise Stage1Abort(f"the keyboard no longer matches the approved baseline (LED index(es) {changed} differ): "
                          "aborting, nothing written; the approved write digest no longer applies")
    if fresh_settings != blob:
        raise Stage1Abort("the settings block differs from the approved baseline: aborting, nothing written")

    # 3. fresh backup BEFORE any state-changing command
    backup = save_backup(backup_dir, fresh, fresh_settings)
    saved = json.loads(backup.read_text(encoding="utf-8"))
    if bytes.fromhex(saved["rgb_hex"]) != fresh.data or bytes.fromhex(saved["settings_hex"]) != fresh_settings:
        raise Stage1Abort(f"backup {backup} does not match what was read: aborting, nothing written")
    st.backup, st.phase = backup, "backed_up"
    out(f"Fresh backup saved and re-checked: {backup}")

    # 4. the write group, rebuilt from the FRESH buffer and required to equal the approved plan
    write = write_rgb_step(build_modified(fresh, lookup(TARGET_KEY).led, TARGET_COLOR), plan.write.name)
    audit_write_step(write, fresh, plan.new)
    if write.digest != APPROVED_WRITE_DIGEST:                       # the fixed, reviewed constant (not plan.write.digest)
        raise Stage1Abort(f"write digest {write.digest} != approved {APPROVED_WRITE_DIGEST}: aborting, nothing written")
    if not confirm(write):
        raise ExperimentAborted("write step not confirmed (nothing written)")
    st.phase = "writing"
    replies: list[bytes] = []
    for i, pkt in enumerate(write.packets, 1):
        out(f"  sending {i:02d}/{len(write.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
        if i == 3 and settings_payload(replies[1:3]) != fresh_settings:      # after AA 10, AA 14, AA 14: before any AA 23
            raise Stage1Abort("settings block changed between the reads: stopped before any AA 23 was sent")
    st.phase = "written"

    # 5. read-back verification
    st.phase = "verifying"
    if not confirm(plan.verify):
        raise ExperimentAborted("verify step not confirmed (the write HAS been sent; verify by eye / HUB)")
    v = _run_group(transport, plan.verify, out)
    after = RgbBuffer(rgb_payload(v[3:10]))
    after_settings = settings_payload(v[1:3])
    st.verified = after == plan.new and after_settings == fresh_settings
    if not st.verified:
        diff = [i for i in range(384) if after.data[i] != plan.new.data[i]]
        raise Stage1Abort(f"VERIFICATION FAILED: read-back differs from the target at bytes {diff[:12]}"
                          f"{' ...' if len(diff) > 12 else ''}, settings unchanged={after_settings == fresh_settings}. "
                          "Stopping; nothing further is sent")
    st.phase = "done"
    out("\nVERIFIED by read-back: only bytes 135-137 changed, A now reads #00FFAA in the device's AA 22 buffer.")
    out("This is a protocol read-back, NOT a physical confirmation. The user must look at key A.")
    return st


RECOVERY = {
    "init": "Nothing was sent.",
    "reading": "Only read-only packets were sent. The keyboard was not changed.",
    "backed_up": "Only read-only packets were sent; a fresh backup exists. The keyboard was not changed.",
    "writing": ("THE WRITE WAS IN PROGRESS. The keyboard may hold a partially written buffer. NOTHING further was sent. "
                "Recovery (separate, separately approved actions): re-write the backup buffer with the restore path, or set "
                "A back to FF0000 in URX HUB or with the onboard Fn+Shift editing. Do not use Reset RGB."),
    "written": "The write completed but was not verified. Check key A by eye and read the buffer back (HUB).",
    "verifying": "The write completed; verification did not finish. Check key A by eye and read the buffer back (HUB).",
    "done": "Completed.",
}


def main(argv=None, hid_module=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--baseline", required=True, help="approved Stage 0 backup json (A must be FF0000 in it)")
    ap.add_argument("--live", action="store_true", help="open MI_01 and send (requires the user's approval)")
    a = ap.parse_args(argv)           # no --key / --color option exists: the target is fixed
    try:
        base, blob = load_baseline(Path(a.baseline))
        plan = build_plan(base, blob)
    except (Stage1Abort, ProtocolError, OSError, ValueError, KeyError) as e:
        _say(f"REFUSED: {e}")
        return 2
    _say(format_plan(plan))
    if not a.live:
        _say("DRY RUN: nothing was sent and no device was opened. Add --live only after the user has approved Stage 1.")
        return 0
    if input("Type exactly 'HUB CLOSED' to confirm URX HUB is fully closed (also in the tray): ").strip() != "HUB CLOSED":
        _say("Aborted: nothing sent.")
        return 1

    def confirm(step: Step) -> bool:
        if step.kind == "write_rgb":
            _say("\n*** THIS STEP CHANGES THE KEYBOARD ***\n" + format_comparison(plan.baseline, plan.new))
        return typed_confirmation(step)

    t = make_transport(hid_module)
    st = State()
    try:
        _say("Opening MI_01 ...")
        info = t.open()
        _say(f"Opened: {info.get('path')!r}  interface={info.get('interface_number')} "
             f"usage_page=0x{info.get('usage_page'):04X} usage=0x{info.get('usage'):04X}")
        run_stage1(t, Path(a.baseline), BACKUP_DIR, confirm, st)
        _say(format_diag(t.diag))
        return 0
    except KeyboardInterrupt:
        _say(f"\nINTERRUPTED by Ctrl+C in phase '{st.phase}'. {RECOVERY[st.phase]}")
        return 130
    except (Stage1Abort, ExperimentAborted, TransportError, ProtocolError, OSError) as e:
        _say(f"\nSTOPPED in phase '{st.phase}' (nothing further is sent, no retry): {e}\n{RECOVERY[st.phase]}")
        if t.diag:
            _say(format_diag(t.diag))
        return 1
    finally:
        try:
            t.close()
            _say("HID device closed.")
        except BaseException as e:
            _say(f"WARNING: closing the HID device failed: {type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
