"""Single-key update logic: read-modify-write of the RGB buffer, as steps that can be dry-run or executed.

Dry-run (`render_plan`) never touches a transport. Execution (`run_single_key_update`) needs an OPEN transport
and a `confirm` callback; it is exercised only with fake transports until the user approves a live test.

Design rules:
  * Every step (a command group exactly as captured from URX HUB) is shown and must be confirmed before ANY of its
    packets is sent. The typed confirmation is bound to a digest of the exact bytes.
  * Read first (AA 22) so all other 127 LEDs are preserved; save a backup before the first state-changing write.
  * Stop immediately on any anomaly. No retries and no automatic clean-up writes: recovery is a separate,
    separately confirmed action (`run_restore`) or URX HUB itself.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .key_mapping import lookup
from .protocol import (ALLOWED_DEFAULT, ALLOWED_WITH_COMMIT, CMD_BEGIN, CMD_END, CMD_READ_RGB, CMD_READ_SETTINGS,
                       CMD_WRITE_RGB, CMD_WRITE_SETTINGS, ProtocolError, control_packet, read_packets, rgb_payload, settings_commit_packets,
                       settings_payload, validate_step, write_rgb_packets)
from .rgb_buffer import RgbBuffer

Confirm = Callable[["Step"], bool]


class ExperimentAborted(RuntimeError):
    """User declined, or a safety check failed before/while sending. Nothing further is sent."""


@dataclass
class Step:
    name: str
    kind: str                      # key into protocol.STEP_SHAPES
    reason: str
    packets: list[bytes]
    expect: str
    live_dependent: bool = False   # payload computed from live read-back; dry-run shows a fixture-based example

    @property
    def digest(self) -> str:
        return hashlib.sha256(b"".join(self.packets)).hexdigest()[:8]


# ------------------------------------------------------------------ step builders
def read_state_step(name: str = "READ current state") -> Step:
    pk = [control_packet(CMD_BEGIN), *read_packets(CMD_READ_SETTINGS), *read_packets(CMD_READ_RGB), control_packet(CMD_END)]
    st = Step(name, "read_state",
              "Fetch the keyboard's current 384-byte RGB buffer (AA 22) and settings block (AA 14), exactly as URX HUB did "
              "before its Esc update. Needed so the write preserves every other key. Host payloads are all zero (read-like).",
              pk, "11 replies, each repeating bytes 0-6 of its request with byte 7 = 0x55; AA 14/AA 22 replies carry data.")
    validate_step(st.kind, st.packets)
    return st


def write_rgb_step(new: RgbBuffer, name: str = "WRITE RGB buffer") -> Step:
    pk = [control_packet(CMD_BEGIN), *read_packets(CMD_READ_SETTINGS), *write_rgb_packets(new.data), control_packet(CMD_END)]
    st = Step(name, "write_rgb",
              "Replay HUB's observed write group: AA 10 (begin), AA 14 x2 (settings re-read, compared with the earlier read), "
              "AA 23 x7 (the complete 384-byte buffer), AA 11 (end). This is the first part of HUB's captured sequence.",
              pk, "11 replies with byte 7 = 0x55; each AA 23 reply must echo its payload exactly; AA 14 replies must equal the earlier read.",
              live_dependent=True)
    validate_step(st.kind, st.packets)
    return st


def commit_step(blob: bytes, name: str = "COMMIT settings (AA 15)") -> Step:
    pk = [control_packet(CMD_BEGIN), *settings_commit_packets(blob), control_packet(CMD_END)]
    st = Step(name, "commit",
              "OPTIONAL. HUB sent this group right after the RGB write: AA 15 x3 re-writes the settings block read by AA 14 "
              "(byte 1 set 0->1, then restored to 0). Its purpose is UNKNOWN; it is only enabled on explicit request.",
              pk, "5 replies with byte 7 = 0x55; each AA 15 reply must echo its payload.", live_dependent=True)
    validate_step(st.kind, st.packets, ALLOWED_WITH_COMMIT)
    return st


def build_modified(base: RgbBuffer, led: int, rgb: tuple[int, int, int]) -> RgbBuffer:
    new = base.with_color(led, rgb)
    changed = base.changed_leds(new)
    if changed != [led] or new.data[: led * 3] != base.data[: led * 3] or new.data[led * 3 + 3:] != base.data[led * 3 + 3:]:
        if not changed:
            raise ProtocolError(f"LED {led} already has colour #{bytes(rgb).hex().upper()}: nothing to change")
        raise ProtocolError("internal check failed: more than the selected LED would change")
    return new


def plan_dry_run(base: RgbBuffer, key: str, rgb: tuple[int, int, int], include_commit: bool = False,
                 verify: bool = False, settings_blob: bytes | None = None) -> list[Step]:
    k = lookup(key)
    steps = [read_state_step(), write_rgb_step(build_modified(base, k.led, rgb))]
    if include_commit:
        steps.append(commit_step(settings_blob if settings_blob is not None else bytes(64)))
    if verify:
        steps.append(read_state_step("VERIFY (read back)"))
    return steps


def render_plan(steps: list[Step]) -> str:
    out = []
    for i, s in enumerate(steps, 1):
        out.append(f"=== Step {i}: {s.name}  [digest {s.digest}]{'  (payload from live read-back; fixture example)' if s.live_dependent else ''}")
        out.append(f"Why: {s.reason}")
        out.append(f"Expect: {s.expect}")
        for j, p in enumerate(s.packets):
            out.append(f"  {i}.{j + 1:02d} OUT AA {p[1]:02X}  {p.hex(' ')}")
        out.append("")
    return "\n".join(out)


# ------------------------------------------------------------------ confirmation
def typed_confirmation(step: Step) -> bool:
    """Interactive confirmation bound to the exact packet bytes. (Used by the future live CLI; never by tests.)"""
    print(render_plan([step]))
    want = f"SEND {step.digest}"
    return input(f"Type exactly '{want}' to send these {len(step.packets)} packets (anything else aborts): ").strip() == want


# ------------------------------------------------------------------ execution (fake transports only until approved)
@dataclass
class RunResult:
    base: RgbBuffer | None = None
    new: RgbBuffer | None = None
    settings: bytes | None = None
    backup_path: Path | None = None
    steps_done: list[str] = field(default_factory=list)
    verified: bool | None = None


def _send(step: Step, transport, confirm: Confirm) -> list[bytes]:
    validate_step(step.kind, step.packets, ALLOWED_WITH_COMMIT if step.kind == "commit" else ALLOWED_DEFAULT)
    if not confirm(step):
        raise ExperimentAborted(f"step {step.name!r} not confirmed")
    return [transport.exchange(p) for p in step.packets]


def save_backup(path_dir: Path, base: RgbBuffer, blob: bytes) -> Path:
    path_dir.mkdir(parents=True, exist_ok=True)
    p = path_dir / f"rgb_backup_{time.strftime('%Y%m%d_%H%M%S')}.json"
    if p.exists():
        raise ExperimentAborted(f"backup file {p} already exists")
    p.write_text(json.dumps({"rgb_hex": base.data.hex(), "settings_hex": blob.hex(),
                             "note": "state read from the keyboard before the first write"}, indent=2), encoding="utf-8")
    return p


def run_single_key_update(transport, key: str, rgb: tuple[int, int, int], confirm: Confirm, backup_dir: Path,
                          include_commit: bool = False, verify: bool = False) -> RunResult:
    k = lookup(key)                                   # refuses anything but physically confirmed keys
    if include_commit and CMD_WRITE_SETTINGS not in transport.allowed:
        raise ExperimentAborted("AA 15 requested but the transport was not explicitly opened with AA 15 allowed")
    res = RunResult()
    if transport.drain_stale():
        raise ExperimentAborted("input reports were already pending: another program may be talking to the keyboard")
    # 1. read
    rs = read_state_step()
    replies = _send(rs, transport, confirm)
    res.settings = settings_payload(replies[1:3])
    res.base = RgbBuffer(rgb_payload(replies[3:10]))
    res.steps_done.append(rs.name)
    # 2. backup BEFORE any state-changing write
    res.backup_path = save_backup(backup_dir, res.base, res.settings)
    # 3. modify exactly one LED and write
    res.new = build_modified(res.base, k.led, rgb)
    ws = write_rgb_step(res.new)
    validate_step(ws.kind, ws.packets)
    if not confirm(ws):
        raise ExperimentAborted(f"step {ws.name!r} not confirmed")
    out = []
    for i, p in enumerate(ws.packets):
        out.append(transport.exchange(p))
        if i == 2 and settings_payload(out[1:3]) != res.settings:      # after AA 10, AA 14, AA 14
            raise ExperimentAborted("settings block changed between the two reads: stopping before any RGB chunk is sent")
    res.steps_done.append(ws.name)
    # 4. optional commit
    if include_commit:
        _send(commit_step(res.settings), transport, confirm)
        res.steps_done.append("COMMIT")
    # 5. optional read-back (read-only group)
    if verify:
        r2 = _send(read_state_step("VERIFY (read back)"), transport, confirm)
        res.verified = RgbBuffer(rgb_payload(r2[3:10])) == res.new
        res.steps_done.append("VERIFY")
    return res


def run_restore(transport, backup_file: Path, confirm: Confirm) -> RgbBuffer:
    """Separately confirmed recovery: write the backed-up buffer back (same group as a normal write)."""
    d = json.loads(Path(backup_file).read_text(encoding="utf-8"))
    buf = RgbBuffer(bytes.fromhex(d["rgb_hex"]))
    blob = bytes.fromhex(d["settings_hex"])
    ws = write_rgb_step(buf, "RESTORE backed-up RGB buffer")
    out = _send(ws, transport, confirm)
    if settings_payload(out[1:3]) != blob:
        raise ExperimentAborted("settings block differs from the backup after restore write")
    return buf
