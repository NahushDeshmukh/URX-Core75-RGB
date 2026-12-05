"""RECOVERY: restore the keyboard's RGB buffer to the original Stage 0 baseline. OFFLINE IMPLEMENTATION ONLY.

    python -I src/recovery.py --baseline backups/rgb_backup_20261205_090749.json [--current <backup.json>]     # DRY, sends nothing

STATUS: live recovery is NOT approved and NOT exposed. There is no --live option; `make_transport()` refuses to build a transport
around the real `hid` module as long as LIVE_RECOVERY_APPROVED is False. `run_recovery()` exists so the flow can be tested against a
simulated keyboard. It has NEVER run on the physical keyboard.

What recovery is (and is not):
  * It writes the pinned baseline RGB buffer back with the already validated group AA 10, AA 14 x2, AA 23 x7, AA 11.
  * It is NOT a factory reset, NOT a firmware operation, NOT a memory erase. It never sends AA 15, never touches the 64-byte
    settings block, never sends anything outside {AA 10, 11, 14, 22, 23}. No retry, no loop, no automatic run.

Roles (kept conceptually separate; see `Snapshot.role`):
  baseline        the immutable Stage 0 backup (raw-file SHA-256 pinned). Never written, never overwritten.
  pre_write       a fresh backup made by every approved write (new file each time, never overwritten).
  current         a FRESH read from the keyboard. Never cached, never trusted from a file.
  last_applied    derived from the append-only ledger (records under backups/, created with mode 'x', never rewritten).

Independence: this module imports only the validated protocol/transport/controller helpers. It never imports src.engine or gui,
and the engine never imports it, so recovery stays available when the GUI or the RGB engine crashes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.controller import (ExperimentAborted, Step, read_state_step, render_plan, save_backup,  # noqa: E402
                            write_rgb_step)
from src.hid_device import Mi01Transport, TransportError  # noqa: E402
from src.key_mapping import KEYS  # noqa: E402
from src.protocol import (CMD_BEGIN, CMD_END, CMD_READ_RGB, CMD_READ_SETTINGS, CMD_WRITE_RGB, ProtocolError,  # noqa: E402
                          RGB_LEN, rgb_payload, settings_payload, validate_step)
from src.rgb_buffer import LED_COUNT, RgbBuffer  # noqa: E402

# --- pins (approved by the user, 2026-12-05). Changing any of them means the plan was NOT reviewed. -------------------
APPROVED_BASELINE_SHA256 = "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"   # raw Stage 0 backup file
APPROVED_READ_DIGEST = "744db02f"
APPROVED_WRITE_DIGEST = "11407522"          # the 11 packets that write the BASELINE buffer; independent of the current state
APPROVED_VERIFY_DIGEST = "744db02f"
LIVE_RECOVERY_APPROVED = False              # flipped only by an explicit, reviewed code change after the user's approval

RECOVERY_ALLOWED = frozenset({CMD_BEGIN, CMD_END, CMD_READ_SETTINGS, CMD_READ_RGB, CMD_WRITE_RGB})   # NO AA 15
RECOVERY_PACKETS = 33                        # 11 read + 11 write + 11 verify
WRITE_SEQUENCE = [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]
BACKUP_DIR = ROOT / "backups"


class RecoveryAbort(RuntimeError):
    """A precondition, gate or verification failed. Nothing further is sent."""


# ------------------------------------------------------------------ snapshots and differences (pure)
@dataclass(frozen=True)
class Snapshot:
    role: str                         # baseline | pre_write | current | last_applied
    rgb: RgbBuffer
    settings: bytes
    source: Path | None = None

    def __post_init__(self):
        if len(self.settings) != 64:
            raise RecoveryAbort(f"settings block is {len(self.settings)} bytes, expected 64")

    @property
    def rgb_sha256(self) -> str:
        return hashlib.sha256(self.rgb.data).hexdigest()


def _parse_backup(raw: bytes, role: str, source: Path) -> Snapshot:
    try:
        d = json.loads(raw.decode("utf-8"))
        return Snapshot(role, RgbBuffer(bytes.fromhex(d["rgb_hex"])), bytes.fromhex(d["settings_hex"]), source)
    except (ValueError, KeyError, TypeError, ProtocolError, UnicodeDecodeError) as e:
        raise RecoveryAbort(f"{source} is not a valid backup file: {e}") from e


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()          # 'rb': never modified


def load_baseline(path: Path) -> Snapshot:
    """Load the ORIGINAL baseline. The raw file must hash to the pinned value (so any edit, even reformatting, is refused)."""
    raw = Path(path).read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if got != APPROVED_BASELINE_SHA256:
        raise RecoveryAbort(f"baseline file SHA-256 {got} != pinned {APPROVED_BASELINE_SHA256}: refusing")
    return _parse_backup(raw, "baseline", Path(path))


def load_snapshot(path: Path, role: str) -> Snapshot:
    """Load any (non-baseline) backup for offline comparison. No pin: the live path never trusts files, it re-reads."""
    return _parse_backup(Path(path).read_bytes(), role, Path(path))


@dataclass(frozen=True)
class LedDiff:
    led: int
    offset: int
    baseline: tuple
    current: tuple
    key: str | None


def key_names() -> dict[int, str]:
    return {k.led: k.name for k in KEYS.values()}


def diff_buffers(baseline: RgbBuffer, current: RgbBuffer) -> list[LedDiff]:
    names = key_names()
    return [LedDiff(i, i * 3, baseline.color(i), current.color(i), names.get(i)) for i in baseline.changed_leds(current)]


def _hex(c) -> str:
    return "#" + bytes(c).hex().upper()


def format_diff(diffs: list[LedDiff]) -> str:
    if not diffs:
        return "No LED differs from the baseline."
    lines = [f"{len(diffs)} LED(s) differ from the baseline (recovery would write the BASELINE value back):"]
    for d in diffs:
        lines.append(f"  LED {d.led:3d}  bytes {d.offset:3d}-{d.offset + 2:3d}  key {d.key or '(unmapped)':<8}  "
                     f"current {_hex(d.current)} -> baseline {_hex(d.baseline)}")
    return "\n".join(lines)


# ------------------------------------------------------------------ plan and audits (pure, offline)
@dataclass
class RecoveryPlan:
    baseline: Snapshot
    read: Step
    write: Step
    verify: Step


def audit_write_step(step: Step, baseline: Snapshot) -> None:
    """Independent check of the exact packets that would carry the recovery write."""
    validate_step("write_rgb", step.packets, RECOVERY_ALLOWED)
    cmds = [p[1] for p in step.packets]
    if cmds != WRITE_SEQUENCE:
        raise RecoveryAbort(f"write group commands {[hex(c) for c in cmds]} != {[hex(c) for c in WRITE_SEQUENCE]}")
    if 0x15 in cmds or any(c not in RECOVERY_ALLOWED for c in cmds):
        raise RecoveryAbort("recovery may only send AA 10, 11, 14, 23 (never AA 15 or anything else)")
    if rgb_payload(step.packets[3:10]) != baseline.rgb.data:
        raise RecoveryAbort("AA 23 payload is not byte-identical to the baseline buffer")
    if step.digest != APPROVED_WRITE_DIGEST:
        raise RecoveryAbort(f"recovery write digest {step.digest} != pinned {APPROVED_WRITE_DIGEST}")


def build_plan(baseline: Snapshot) -> RecoveryPlan:
    if baseline.role != "baseline":
        raise RecoveryAbort("the recovery target must be the baseline snapshot")
    write = write_rgb_step(baseline.rgb, "RECOVERY 3: WRITE the original baseline RGB buffer")
    audit_write_step(write, baseline)
    plan = RecoveryPlan(baseline, read_state_step("RECOVERY 1: READ current state (fresh, read-only)"), write,
                        read_state_step("RECOVERY 4: VERIFY read-back (read-only)"))
    for name, got, want in (("READ", plan.read.digest, APPROVED_READ_DIGEST), ("WRITE", plan.write.digest, APPROVED_WRITE_DIGEST),
                            ("VERIFY", plan.verify.digest, APPROVED_VERIFY_DIGEST)):
        if got != want:
            raise RecoveryAbort(f"planned {name} digest {got} != pinned {want}: refusing, nothing sent")
    return plan


# ------------------------------------------------------------------ append-only ledger (new files only, never rewritten)
def write_ledger_record(ledger_dir: Path, event: str, **fields) -> Path:
    """Create ONE new record file with exclusive creation ('x'). An existing file is never overwritten."""
    ledger_dir = Path(ledger_dir)
    ledger_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    seqs = [int(p.name.split("_")[2]) for p in ledger_dir.glob("recovery_ledger_[0-9][0-9][0-9][0-9]_*.json")]
    first = max(seqs, default=0) + 1          # sequence number first, so names sort in the order the records were made
    for n in range(first, first + 100):       # bounded: exclusive creation, an existing file is never touched
        p = ledger_dir / f"recovery_ledger_{n:04d}_{stamp}_{event}.json"
        try:
            with open(p, "x", encoding="utf-8") as f:
                json.dump({"event": event, "time_local": time.strftime("%Y-%m-%d %H:%M:%S"), **fields}, f, indent=2)
            return p
        except FileExistsError:
            continue
    raise RecoveryAbort("could not create a new ledger record")


def read_ledger(ledger_dir: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) | {"file": p.name}
            for p in sorted(Path(ledger_dir).glob("recovery_ledger_[0-9][0-9][0-9][0-9]_*.json"))]


def last_applied(ledger_dir: Path) -> dict | None:
    """The newest record of a VERIFIED recovery (the 'last known applied state' derived from the ledger), or None."""
    ok = [r for r in read_ledger(ledger_dir) if r.get("event") == "recovery_verified"]
    return ok[-1] if ok else None


# ------------------------------------------------------------------ confirmation helpers (interactive; tests inject fakes)
def typed_led_count(expected: int) -> bool:
    """The user must type the exact number of differing LEDs (rule 9)."""
    return input(f"Type the exact number of differing LEDs ({expected}) to continue (anything else aborts): ").strip() == str(expected)


# ------------------------------------------------------------------ execution (fake transports only until approved)
@dataclass
class State:
    phase: str = "init"    # init -> reading -> checked -> backed_up -> writing -> written -> verifying -> done | already_at_baseline
    backup: Path | None = None
    fresh: RgbBuffer | None = None
    diff: list = field(default_factory=list)
    verified: bool | None = None
    ledger: list = field(default_factory=list)


def make_transport(hid_module=None) -> Mi01Transport:
    if hid_module is None and not LIVE_RECOVERY_APPROVED:
        raise RecoveryAbort("live recovery is NOT approved: refusing to build a transport around the real hid module")
    return Mi01Transport(hid_module=hid_module, max_packets=RECOVERY_PACKETS, allowed=RECOVERY_ALLOWED)


def _run_group(transport: Mi01Transport, step: Step, out) -> list[bytes]:
    replies = []
    for i, pkt in enumerate(step.packets, 1):
        out(f"  sending {i:02d}/{len(step.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
    return replies


def run_recovery(transport: Mi01Transport, baseline_path: Path, backup_dir: Path, confirm, confirm_led_count,
                 state: State | None = None, out=print, ledger_dir: Path | None = None) -> State:
    """The whole recovery flow. NEVER called automatically; no entry point opens the real keyboard.

    confirm(step) -> bool            digest-bound confirmation of each packet group (typed `SEND <digest>` in a live CLI)
    confirm_led_count(n) -> bool     the user must have typed the exact number of differing LEDs
    """
    st = state if state is not None else State()
    ledger_dir = Path(ledger_dir) if ledger_dir is not None else Path(backup_dir)
    baseline_path = Path(baseline_path)
    baseline = load_baseline(baseline_path)                               # hash-pinned
    plan = build_plan(baseline)
    out(f"Plan digests: READ {plan.read.digest}  WRITE {plan.write.digest}  VERIFY {plan.verify.digest}")
    if transport.allowed != RECOVERY_ALLOWED:
        raise RecoveryAbort("transport allow-list is not the recovery allow-list")

    if transport.drain_stale():
        raise RecoveryAbort("input reports were already pending: another program may be using the keyboard")

    # 1. fresh read (read-only). The current state is never assumed.
    st.phase = "reading"
    if not confirm(plan.read):
        raise ExperimentAborted("read step not confirmed")
    r = _run_group(transport, plan.read, out)
    cur_settings = settings_payload(r[1:3])
    current = RgbBuffer(rgb_payload(r[3:10]))                              # validates 384 bytes
    st.fresh = current

    # 2. validation gates (nothing is written if any fails)
    if cur_settings != baseline.settings:                                   # rule 4/5: never touch / silently accept settings
        raise RecoveryAbort("the settings block differs from the baseline: REFUSING recovery (restoring RGB alone may not restore the "
                            "original state; this needs a separate review). Nothing written.")
    st.diff = diff_buffers(baseline.rgb, current)
    st.phase = "checked"
    out(format_diff(st.diff))
    if not st.diff:
        st.phase = "already_at_baseline"
        out("Already at the baseline: nothing to recover, NOTHING WRITTEN.")
        return st

    # 3. the user must acknowledge exactly what will be overwritten
    if not confirm_led_count(len(st.diff)):
        raise ExperimentAborted("the differing-LED count was not confirmed (nothing written)")

    # 4. fresh pre-recovery backup BEFORE any state-changing command, never over the baseline or an existing file
    backup = save_backup(backup_dir, current, cur_settings)
    if backup.resolve() == baseline_path.resolve():
        raise RecoveryAbort("refusing: the backup would overwrite the original baseline")
    saved = json.loads(backup.read_text(encoding="utf-8"))
    if bytes.fromhex(saved["rgb_hex"]) != current.data or bytes.fromhex(saved["settings_hex"]) != cur_settings:
        raise RecoveryAbort(f"backup {backup} does not match what was read: aborting, nothing written")
    st.backup, st.phase = backup, "backed_up"
    st.ledger.append(write_ledger_record(ledger_dir, "pre_recovery_backup", role="pre_write", backup_file=backup.name,
                                         rgb_sha256=hashlib.sha256(current.data).hexdigest(), differing_leds=len(st.diff),
                                         baseline_sha256=APPROVED_BASELINE_SHA256))
    out(f"Fresh pre-recovery backup saved and re-checked: {backup}")

    # 5. the write: rebuilt, re-audited, bound to the pinned digest, separately confirmed
    write = write_rgb_step(baseline.rgb, plan.write.name)
    audit_write_step(write, baseline)
    if not confirm(write):
        raise ExperimentAborted("write step not confirmed (nothing written)")
    st.ledger.append(write_ledger_record(ledger_dir, "recovery_write_started", write_digest=write.digest,
                                         pre_recovery_backup=backup.name))
    st.phase = "writing"
    try:
        replies: list[bytes] = []
        for i, pkt in enumerate(write.packets, 1):
            out(f"  sending {i:02d}/{len(write.packets)}  AA {pkt[1]:02X}")
            replies.append(transport.exchange(pkt))
            if i == 3 and settings_payload(replies[1:3]) != baseline.settings:     # before any AA 23
                raise RecoveryAbort("settings block changed between the reads: stopped before any AA 23 was sent")
        st.phase = "written"

        # 6. verification: a FRESH read, compared byte for byte. Acknowledgements prove nothing about the stored colours.
        st.phase = "verifying"
        if not confirm(plan.verify):
            raise ExperimentAborted("verify step not confirmed (the write HAS been sent; verify by reading back)")
        v = _run_group(transport, plan.verify, out)
        after = RgbBuffer(rgb_payload(v[3:10]))
        after_settings = settings_payload(v[1:3])
        st.verified = after.data == baseline.rgb.data and after_settings == baseline.settings
        if not st.verified:
            diff = [i for i in range(RGB_LEN) if after.data[i] != baseline.rgb.data[i]]
            st.ledger.append(write_ledger_record(ledger_dir, "recovery_verification_failed",
                                                 rgb_sha256=hashlib.sha256(after.data).hexdigest(), differing_bytes=len(diff),
                                                 settings_unchanged=after_settings == baseline.settings))
            raise RecoveryAbort(f"RECOVERY FAILED: read-back differs from the baseline at bytes {diff[:12]}"
                                f"{' ...' if len(diff) > 12 else ''}, settings equal={after_settings == baseline.settings}. "
                                "Stopping; nothing further is sent; no retry.")
    except (KeyboardInterrupt, TransportError, RecoveryAbort, ExperimentAborted, ProtocolError, OSError) as e:
        if not isinstance(e, RecoveryAbort) or "RECOVERY FAILED" not in str(e):     # verification failure already recorded
            try:
                st.ledger.append(write_ledger_record(ledger_dir, "recovery_interrupted", phase=st.phase,
                                                     error=f"{type(e).__name__}: {e}"))
            except Exception:                                                        # a ledger problem must not mask the error
                pass
        raise
    if baseline_path.exists() and file_sha256(baseline_path) != APPROVED_BASELINE_SHA256:
        raise RecoveryAbort("the original baseline file changed during recovery (this must never happen)")
    st.phase = "done"
    st.ledger.append(write_ledger_record(ledger_dir, "recovery_verified", role="last_applied",
                                         rgb_sha256=hashlib.sha256(after.data).hexdigest(), baseline_sha256=APPROVED_BASELINE_SHA256))
    out("\nVERIFIED by read-back: the RGB buffer is byte-identical to the baseline and the settings block is unchanged.")
    out("This is a protocol read-back; it does not by itself prove what the LEDs look like.")
    return st


RECOVERY = {
    "init": "Nothing was sent.",
    "reading": "Only read-only packets were sent. The keyboard was not changed.",
    "checked": "Only read-only packets were sent. The keyboard was not changed.",
    "already_at_baseline": "Nothing was written.",
    "backed_up": "Only read-only packets were sent; a fresh backup exists. The keyboard was not changed.",
    "writing": ("THE WRITE WAS IN PROGRESS. The keyboard MAY BE IN A PARTIAL STATE (some AA 23 chunks may have been applied). NOTHING "
                "further was sent and nothing will be retried automatically. Next: a read-only inspection, then a separately "
                "approved recovery run. Fallbacks: URX HUB, or the onboard Fn+Shift editing."),
    "written": "The write completed but was not verified. The state is unconfirmed: read it back before assuming anything.",
    "verifying": "The write completed; verification did not finish. The state is unconfirmed: read it back.",
    "done": "Completed.",
}


# ------------------------------------------------------------------ dry-run CLI (the only entry point; sends nothing)
def format_plan(plan: RecoveryPlan) -> str:
    return "\n".join([
        "RECOVERY PLAN (DRY: restore the original baseline RGB buffer). NOTHING IS SENT IN THIS OUTPUT.",
        "STATUS: live recovery is NOT approved and NOT available. This is an offline plan only.",
        f"Digests: READ {plan.read.digest}   WRITE {plan.write.digest}   VERIFY {plan.verify.digest}",
        "Commands the recovery can ever send: AA 10, AA 11, AA 14, AA 22, AA 23. AA 15, resets, erase and firmware commands are refused.",
        f"Packet budget: {RECOVERY_PACKETS} (11 read + 11 write + 11 verify). No retries.", "",
        render_plan([plan.read, plan.write, plan.verify])])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--baseline", required=True, help="the original Stage 0 backup json (raw-file SHA-256 is pinned)")
    ap.add_argument("--current", help="optional backup json to compare offline (stands in for a fresh keyboard read)")
    a = ap.parse_args(argv)                               # deliberately NO --live
    try:
        baseline = load_baseline(Path(a.baseline))
        plan = build_plan(baseline)
        cur = load_snapshot(Path(a.current), "current") if a.current else None
    except (RecoveryAbort, ProtocolError, OSError, ValueError, KeyError) as e:
        print(f"REFUSED: {e}")
        return 2
    print(format_plan(plan))
    if cur is not None:
        print("OFFLINE COMPARISON against", a.current)
        if cur.settings != baseline.settings:
            print("The settings block differs from the baseline: recovery would REFUSE.")
        print(format_diff(diff_buffers(baseline.rgb, cur.rgb)))
    print("DRY RUN: nothing was sent and no device was opened. Live recovery is not approved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
