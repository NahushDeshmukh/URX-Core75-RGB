"""STAGE 2: two keys in ONE AA 23 transaction. A is PRESERVED (#00FFAA), S changes #0000FF -> #FFFF00.

    python -I src/live_stage2.py --baseline backups/rgb_backup_20261205_090749.json          # DRY: prints the plan, sends nothing
    python -I src/live_stage2.py --baseline backups/rgb_backup_20261205_090749.json --live   # live (needs the user's approval)

PREPARED FOR REVIEW. NOT RUN AGAINST HARDWARE. Do not run it without the user's explicit approval.

The keyboard state is NEVER assumed: it is read from the device and must match the approved expectation exactly.
The expectation is derived, offline, from the pinned Stage 0 backup (A red, S blue) plus the Stage 1 change (A -> #00FFAA),
and is itself pinned by a SHA-256 constant.

Order of events (every step needs its own typed `SEND <digest>`; the first typed answer is `HUB CLOSED`):
  1. load the Stage 0 backup (raw-file SHA-256 pinned), derive the expected pre-write buffer, pin its SHA-256
  2. build the target buffer = expected buffer with ONLY bytes 138-140 (key S) replaced by FF FF 00; audit the AA 23 packets;
     pin the READ / WRITE / VERIFY digests (all before any device is opened)
  3. open MI_01 only; bounded stale-input check
  4. READ (AA 10, AA 14 x2, AA 22 x7, AA 11) -> fresh buffer + settings block
  5. ABORT unless A == 00FFAA, S == 0000FF, the whole fresh buffer == the expected buffer and the settings block == Stage 0's
  6. save a FRESH backup (backups/rgb_backup_<time>.json) BEFORE any state-changing command
  7. WRITE (AA 10, AA 14 x2, AA 23 x7, AA 11): the verified group; AA 14 replies must equal the read before the first AA 23
  8. VERIFY by a fresh AA 22 read-back: the whole buffer must equal the target; A still #00FFAA, S now #FFFF00
  9. close the device (always, in `finally`)

Commands this script can send (allow-list enforced by the transport BEFORE hid.write): AA 10, AA 11, AA 14, AA 22, AA 23.
AA 15 (and anything else) is impossible. No retries, no loops, no automatic recovery write; the first anomaly stops everything.
Cap: 33 packets (11 + 11 + 11). No option exists to choose other keys or colours.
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

# --- fixed targets -----------------------------------------------------------------------------------------------
KEEP_KEY, KEEP_OFFSET, KEEP_COLOR = "A", 135, (0x00, 0xFF, 0xAA)             # preserved: must be #00FFAA before and after
TARGET_KEY, TARGET_OFFSET = "S", 138                                         # bytes 138, 139, 140
EXPECTED_CURRENT = (0x00, 0x00, 0xFF)                                        # S must be blue
TARGET_COLOR = (0xFF, 0xFF, 0x00)                                            # S becomes yellow (#FFFF00)
CHANGED_BYTES = [TARGET_OFFSET, TARGET_OFFSET + 1, TARGET_OFFSET + 2]

# --- approved by the user's review (fixed constants; changing one means the plan was NOT reviewed) -----------------
APPROVED_STAGE0_BASELINE_SHA256 = "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"   # raw Stage 0 backup file
APPROVED_EXPECTED_BUFFER_SHA256 = "4670469c10e2a170ebf2059fee6c7619560d3d4850e21438ecca1d100c204cf3"        # SHA-256 of the 384-byte pre-write buffer (Stage 0 + A -> 00FFAA)
APPROVED_READ_DIGEST = "744db02f"
APPROVED_WRITE_DIGEST = "f7bd2ace"
APPROVED_VERIFY_DIGEST = "744db02f"

STAGE2_ALLOWED = frozenset({CMD_BEGIN, CMD_END, CMD_READ_SETTINGS, CMD_READ_RGB, CMD_WRITE_RGB})   # NO AA 15
STAGE2_PACKETS = 33
BACKUP_DIR = ROOT / "backups"
WRITE_SEQUENCE = [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]


class Stage2Abort(RuntimeError):
    """A precondition or a verification failed. Nothing further is sent."""


@dataclass
class State:
    phase: str = "init"       # init -> reading -> backed_up -> writing -> written -> verifying -> done
    backup: Path | None = None
    fresh: RgbBuffer | None = None
    verified: bool | None = None


@dataclass
class Plan:
    stage0: RgbBuffer
    settings: bytes
    expected: RgbBuffer       # what the keyboard must contain before the write
    new: RgbBuffer            # what it must contain after the write
    read: Step
    write: Step
    verify: Step


def hexc(t) -> str:
    return "#" + bytes(t).hex().upper()


# ------------------------------------------------------------------ planning and audits (pure, offline)
def load_stage0_baseline(path: Path) -> tuple[RgbBuffer, bytes]:
    raw = Path(path).read_bytes()                                    # 'rb': never modified
    got = hashlib.sha256(raw).hexdigest()
    if got != APPROVED_STAGE0_BASELINE_SHA256:
        raise Stage2Abort(f"baseline file SHA-256 {got} != approved Stage 0 backup {APPROVED_STAGE0_BASELINE_SHA256}")
    d = json.loads(raw.decode("utf-8"))
    rgb = RgbBuffer(bytes.fromhex(d["rgb_hex"]))
    blob = bytes.fromhex(d["settings_hex"])
    if len(blob) != 64:
        raise Stage2Abort(f"baseline settings block is {len(blob)} bytes, expected 64")
    return rgb, blob


def derive_expected(stage0: RgbBuffer) -> RgbBuffer:
    """The state Stage 1 should have left: the Stage 0 buffer with A = 00FFAA and nothing else changed."""
    if tuple(stage0.data[KEEP_OFFSET:KEEP_OFFSET + 3]) != (0xFF, 0x00, 0x00):
        raise Stage2Abort("Stage 0 baseline must have A = #FF0000")
    if tuple(stage0.data[TARGET_OFFSET:TARGET_OFFSET + 3]) != EXPECTED_CURRENT:
        raise Stage2Abort(f"Stage 0 baseline must have S = {hexc(EXPECTED_CURRENT)}")
    exp = stage0.with_color(KEEP_OFFSET // 3, KEEP_COLOR)
    got = hashlib.sha256(exp.data).hexdigest()
    if got != APPROVED_EXPECTED_BUFFER_SHA256:
        raise Stage2Abort(f"expected pre-write buffer SHA-256 {got} != approved {APPROVED_EXPECTED_BUFFER_SHA256}")
    return exp


def assert_only_s_changes(old: RgbBuffer, new: RgbBuffer) -> None:
    """Exactly three bytes differ (S: 138-140). A's three bytes are NOT among them and stay #00FFAA."""
    diff = [i for i in range(len(old.data)) if old.data[i] != new.data[i]]
    if diff != CHANGED_BYTES:
        raise Stage2Abort(f"target buffer would change bytes {diff}, expected only {CHANGED_BYTES}")
    if tuple(new.data[TARGET_OFFSET:TARGET_OFFSET + 3]) != TARGET_COLOR:
        raise Stage2Abort("target bytes are not the approved colour")
    if tuple(new.data[KEEP_OFFSET:KEEP_OFFSET + 3]) != KEEP_COLOR or tuple(old.data[KEEP_OFFSET:KEEP_OFFSET + 3]) != KEEP_COLOR:
        raise Stage2Abort("A is not #00FFAA before and after")


def audit_write_step(step: Step, base: RgbBuffer, new: RgbBuffer) -> None:
    """Independent check of the exact packets that would carry the write."""
    validate_step("write_rgb", step.packets, STAGE2_ALLOWED)
    cmds = [p[1] for p in step.packets]
    if cmds != WRITE_SEQUENCE:
        raise Stage2Abort(f"write group commands {[hex(c) for c in cmds]} != {[hex(c) for c in WRITE_SEQUENCE]}")
    if 0x15 in cmds:
        raise Stage2Abort("AA 15 must never be part of Stage 2")
    sent = rgb_payload(step.packets[3:10])
    if sent != new.data:
        raise Stage2Abort("AA 23 payload differs from the target buffer")
    diff = [i for i in range(len(sent)) if sent[i] != base.data[i]]
    if diff != CHANGED_BYTES:
        raise Stage2Abort(f"AA 23 payload differs from the expected pre-write buffer at {diff}, expected only {CHANGED_BYTES}")
    if tuple(sent[KEEP_OFFSET:KEEP_OFFSET + 3]) != KEEP_COLOR:
        raise Stage2Abort("AA 23 payload does not carry A = #00FFAA")


def resolve_keys() -> None:
    a = lookup(KEEP_KEY)                                              # A: confirmed (evidence recorded in key_mapping)
    if a.offset != KEEP_OFFSET:
        raise Stage2Abort(f"key_mapping says A is at offset {a.offset}, expected {KEEP_OFFSET}")
    # S is capture-supported only (S_BLUE.pcapng), NOT physically confirmed. The user explicitly asked for this test, so the
    # confirmation requirement is waived for this one key and this one offset; key_mapping.py is not changed.
    s = lookup(TARGET_KEY, require_confirmed=False)
    if s.offset != TARGET_OFFSET:
        raise Stage2Abort(f"key_mapping says S is at offset {s.offset}, expected {TARGET_OFFSET}")


def build_plan(stage0: RgbBuffer, settings: bytes) -> Plan:
    resolve_keys()
    expected = derive_expected(stage0)
    new = build_modified(expected, TARGET_OFFSET // 3, TARGET_COLOR)
    assert_only_s_changes(expected, new)
    write = write_rgb_step(new, "STAGE 2.3: WRITE RGB buffer (S -> #FFFF00; A stays #00FFAA)")
    audit_write_step(write, expected, new)
    plan = Plan(stage0, settings, expected, new,
                read_state_step("STAGE 2.1: READ current state (fresh, read-only)"), write,
                read_state_step("STAGE 2.4: VERIFY read-back (read-only)"))
    for name, got, want in (("READ", plan.read.digest, APPROVED_READ_DIGEST),
                            ("WRITE", plan.write.digest, APPROVED_WRITE_DIGEST),
                            ("VERIFY", plan.verify.digest, APPROVED_VERIFY_DIGEST)):
        if got != want:
            raise Stage2Abort(f"planned {name} digest {got} != approved {want}: refusing, nothing sent")
    return plan


def format_comparison(base: RgbBuffer, new: RgbBuffer) -> str:
    lines = ["Before / after (S changes; A is only checked, not changed):",
             f"  S  offset {TARGET_OFFSET} (LED {TARGET_OFFSET // 3}): {hexc(base.data[138:141])} -> {hexc(new.data[138:141])}",
             f"  A  offset {KEEP_OFFSET} (LED {KEEP_OFFSET // 3}): {hexc(base.data[135:138])} -> {hexc(new.data[135:138])}   (must stay {hexc(KEEP_COLOR)})",
             "  bytes changed: 3 (138, 139, 140)   bytes identical: 381 (including A's 3 bytes, 135-137)",
             "  AA 23 chunks (offset, length):"]
    for off, ln in RGB_LAYOUT:
        touched = off <= TARGET_OFFSET < off + ln
        same = base.data[off:off + ln] == new.data[off:off + ln]
        lines.append(f"    ({off:3d},{ln}) bytes {off}-{off + ln - 1}: "
                     f"{'CONTAINS the S change (and the unchanged A triplet)' if touched else 'identical to the expected buffer' if same else 'DIFFERS (unexpected)'}")
    return "\n".join(lines)


def format_plan(plan: Plan) -> str:
    return "\n".join([
        "STAGE 2 PLAN (one AA 23 transaction: S #0000FF -> #FFFF00, A stays #00FFAA). NOTHING IS SENT IN THIS OUTPUT.",
        "WARNING: key S is capture-supported only (S_BLUE.pcapng), not physically confirmed; this test is its first physical check.",
        f"Digests: READ {plan.read.digest}   WRITE {plan.write.digest}   VERIFY {plan.verify.digest}",
        "Commands this script can send: AA 10, AA 11, AA 14, AA 22, AA 23. AA 15 and everything else are refused.",
        "Packet budget: 11 read + 11 write + 11 verify = 33. No retries, no recovery writes.", "",
        format_comparison(plan.expected, plan.new), "",
        render_plan([plan.read, plan.write, plan.verify])])


# ------------------------------------------------------------------ execution (fake transports in tests until approved)
def make_transport(hid_module=None) -> Mi01Transport:
    return Mi01Transport(hid_module=hid_module, max_packets=STAGE2_PACKETS, allowed=STAGE2_ALLOWED)


def _run_group(transport: Mi01Transport, step: Step, out) -> list[bytes]:
    replies = []
    for i, pkt in enumerate(step.packets, 1):
        out(f"  sending {i:02d}/{len(step.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
    return replies


def run_stage2(transport: Mi01Transport, baseline_path: Path, backup_dir: Path, confirm, state: State | None = None,
               out=_say) -> State:
    st = state if state is not None else State()
    stage0, blob = load_stage0_baseline(baseline_path)
    plan = build_plan(stage0, blob)
    out(f"Plan digests: READ {plan.read.digest}  WRITE {plan.write.digest}  VERIFY {plan.verify.digest}")

    if transport.drain_stale():
        raise Stage2Abort("input reports were already pending: another program may be using the keyboard")

    # 1. fresh read (read-only)
    st.phase = "reading"
    if not confirm(plan.read):
        raise ExperimentAborted("read step not confirmed")
    r = _run_group(transport, plan.read, out)
    fresh_settings = settings_payload(r[1:3])
    fresh = RgbBuffer(rgb_payload(r[3:10]))
    st.fresh = fresh

    # 2. preconditions on the FRESH state: nothing is written unless all hold
    a = tuple(fresh.data[KEEP_OFFSET:KEEP_OFFSET + 3])
    if a != KEEP_COLOR:
        raise Stage2Abort(f"A currently reads {hexc(a)}, expected {hexc(KEEP_COLOR)}: aborting, nothing written")
    s = tuple(fresh.data[TARGET_OFFSET:TARGET_OFFSET + 3])
    if s != EXPECTED_CURRENT:
        raise Stage2Abort(f"S currently reads {hexc(s)}, expected {hexc(EXPECTED_CURRENT)}: aborting, nothing written")
    if fresh.data != plan.expected.data:
        raise Stage2Abort(f"the keyboard does not match the approved expected buffer (LED index(es) "
                          f"{plan.expected.changed_leds(fresh)} differ): aborting, nothing written; the approved write digest no longer applies")
    if fresh_settings != blob:
        raise Stage2Abort("the settings block differs from the approved Stage 0 baseline: aborting, nothing written")

    # 3. fresh backup BEFORE any state-changing command
    backup = save_backup(backup_dir, fresh, fresh_settings)
    saved = json.loads(backup.read_text(encoding="utf-8"))
    if bytes.fromhex(saved["rgb_hex"]) != fresh.data or bytes.fromhex(saved["settings_hex"]) != fresh_settings:
        raise Stage2Abort(f"backup {backup} does not match what was read: aborting, nothing written")
    st.backup, st.phase = backup, "backed_up"
    out(f"Fresh backup saved and re-checked: {backup}")

    # 4. the write group, rebuilt from the FRESH buffer, re-audited, and required to equal the fixed approved digest
    new = build_modified(fresh, TARGET_OFFSET // 3, TARGET_COLOR)
    write = write_rgb_step(new, plan.write.name)
    audit_write_step(write, fresh, new)
    if write.digest != APPROVED_WRITE_DIGEST:                       # the fixed, reviewed constant
        raise Stage2Abort(f"write digest {write.digest} != approved {APPROVED_WRITE_DIGEST}: aborting, nothing written")
    if not confirm(write):
        raise ExperimentAborted("write step not confirmed (nothing written)")
    st.phase = "writing"
    replies: list[bytes] = []
    for i, pkt in enumerate(write.packets, 1):
        out(f"  sending {i:02d}/{len(write.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
        if i == 3 and settings_payload(replies[1:3]) != fresh_settings:      # after AA 10, AA 14, AA 14: before any AA 23
            raise Stage2Abort("settings block changed between the reads: stopped before any AA 23 was sent")
    st.phase = "written"

    # 5. read-back verification of BOTH keys and of everything else
    st.phase = "verifying"
    if not confirm(plan.verify):
        raise ExperimentAborted("verify step not confirmed (the write HAS been sent; verify by eye / HUB)")
    v = _run_group(transport, plan.verify, out)
    after = RgbBuffer(rgb_payload(v[3:10]))
    after_settings = settings_payload(v[1:3])
    a_ok = tuple(after.data[KEEP_OFFSET:KEEP_OFFSET + 3]) == KEEP_COLOR
    s_ok = tuple(after.data[TARGET_OFFSET:TARGET_OFFSET + 3]) == TARGET_COLOR
    st.verified = after == new and after_settings == fresh_settings and a_ok and s_ok
    out(f"Read-back: A = {hexc(after.data[135:138])} ({'ok' if a_ok else 'WRONG'}), "
        f"S = {hexc(after.data[138:141])} ({'ok' if s_ok else 'WRONG'})")
    if not st.verified:
        diff = [i for i in range(384) if after.data[i] != new.data[i]]
        raise Stage2Abort(f"VERIFICATION FAILED: read-back differs from the target at bytes {diff[:12]}"
                          f"{' ...' if len(diff) > 12 else ''}, settings unchanged={after_settings == fresh_settings}. "
                          "Stopping; nothing further is sent")
    st.phase = "done"
    out("\nVERIFIED by read-back: only bytes 138-140 changed; S reads #FFFF00 and A still reads #00FFAA in the device's AA 22 buffer.")
    out("This is a protocol read-back, NOT a physical confirmation. The user must look at keys S and A.")
    return st


RECOVERY = {
    "init": "Nothing was sent.",
    "reading": "Only read-only packets were sent. The keyboard was not changed.",
    "backed_up": "Only read-only packets were sent; a fresh backup exists. The keyboard was not changed.",
    "writing": ("THE WRITE WAS IN PROGRESS. The keyboard may hold a partially written buffer (S and/or any other key could be "
                "affected). NOTHING further was sent. Recovery (separate, separately approved actions): re-write the fresh "
                "backup, or set S back to blue (0000FF) and A to #00FFAA in URX HUB or with the onboard Fn+Shift editing. Do not use Reset RGB."),
    "written": "The write completed but was not verified. Check keys S and A by eye and read the buffer back (HUB).",
    "verifying": "The write completed; verification did not finish. Check keys S and A by eye and read the buffer back (HUB).",
    "done": "Completed.",
}


def main(argv=None, hid_module=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--baseline", required=True, help="the approved Stage 0 backup json (raw-file SHA-256 is pinned)")
    ap.add_argument("--live", action="store_true", help="open MI_01 and send (requires the user's approval)")
    a = ap.parse_args(argv)           # no --key / --color option exists: the targets are fixed
    try:
        stage0, blob = load_stage0_baseline(Path(a.baseline))
        plan = build_plan(stage0, blob)
    except (Stage2Abort, ProtocolError, OSError, ValueError, KeyError) as e:
        _say(f"REFUSED: {e}")
        return 2
    _say(format_plan(plan))
    if not a.live:
        _say("DRY RUN: nothing was sent and no device was opened. Add --live only after the user has approved Stage 2.")
        return 0
    if input("Type exactly 'HUB CLOSED' to confirm URX HUB is fully closed (also in the tray): ").strip() != "HUB CLOSED":
        _say("Aborted: nothing sent.")
        return 1

    def confirm(step: Step) -> bool:
        if step.kind == "write_rgb":
            _say("\n*** THIS STEP CHANGES THE KEYBOARD ***\n" + format_comparison(plan.expected, plan.new))
        return typed_confirmation(step)

    t = make_transport(hid_module)
    st = State()
    try:
        _say("Opening MI_01 ...")
        info = t.open()
        _say(f"Opened: {info.get('path')!r}  interface={info.get('interface_number')} "
             f"usage_page=0x{info.get('usage_page'):04X} usage=0x{info.get('usage'):04X}")
        run_stage2(t, Path(a.baseline), BACKUP_DIR, confirm, st)
        _say(format_diag(t.diag))
        return 0
    except KeyboardInterrupt:
        _say(f"\nINTERRUPTED by Ctrl+C in phase '{st.phase}'. {RECOVERY[st.phase]}")
        return 130
    except (Stage2Abort, ExperimentAborted, TransportError, ProtocolError, OSError) as e:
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
