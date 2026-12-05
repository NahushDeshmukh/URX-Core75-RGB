"""STAGE 0: strictly read-only first contact with the keyboard (MI_01 only).

    python -I src/live_stage0.py            # default: prints the 11 packets and exits. Imports no `hid`, opens nothing.
    python -I src/live_stage0.py --live     # opens MI_01 and sends the 11 read packets after typed confirmations

THIS FILE HAS NOT BEEN RUN AGAINST HARDWARE. It was prepared for the user's review; it must be run only after the user
says so. What it can do (and, by construction, nothing else):

  1. (live only) require two typed confirmations: 'HUB CLOSED' and 'SEND <digest of the 11 packets>'
  2. open exactly one HID collection: VID 36B0 / PID 3021 / interface 1 / usage page 0xFF60 / usage 0x61 (MI_01);
     any MI_00 / MI_02 / Col05 path is refused by `select_device`
  3. send the documented read group in lock-step:  AA 10, AA 14 x2, AA 22 x7, AA 11  (all host payloads zero)
  4. reconstruct the 384-byte RGB buffer and the 64-byte settings block from the replies
  5. save a complete backup (backups/rgb_backup_<time>.json) and a packet-level diagnostics file
  6. print the buffer and the known key colours
  7. close the device (always, in `finally`)

Hard limits, enforced in code and tests:
  * the transport is created with the allow-list {AA 10, AA 11, AA 14, AA 22}: AA 23, AA 15 and every other command are
    refused by `Mi01Transport.exchange` BEFORE anything reaches hid.write (so this script cannot write RGB even by mistake)
  * exactly 11 packets (cap 11), one request -> one reply, no retry, no loop; the first anomaly stops the run
  * no feature reports, no other report IDs, no other interface
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from src.controller import read_state_step, render_plan, save_backup  # noqa: E402
from src.hid_device import (DRAIN_DEADLINE_S, DRAIN_MAX_REPORTS, DRAIN_POLL_MS, Mi01Transport,  # noqa: E402
                            TransportError)
from src.key_mapping import KEYS  # noqa: E402
from src.protocol import (CMD_BEGIN, CMD_END, CMD_READ_RGB, CMD_READ_SETTINGS, ProtocolError, rgb_payload,  # noqa: E402
                          settings_payload, validate_step)
from src.rgb_buffer import RgbBuffer  # noqa: E402

STAGE0_ALLOWED = frozenset({CMD_BEGIN, CMD_END, CMD_READ_SETTINGS, CMD_READ_RGB})   # no AA 23, no AA 15
STAGE0_PACKETS = 11
BACKUP_DIR = ROOT / "backups"


def make_transport(hid_module=None) -> Mi01Transport:
    return Mi01Transport(hid_module=hid_module, max_packets=STAGE0_PACKETS, allowed=STAGE0_ALLOWED)


def format_buffer(buf: RgbBuffer) -> str:
    lines = ["Full 384-byte buffer as 128 R,G,B triplets (LED index = offset / 3):"]
    for row in range(0, 128, 8):
        lines.append(f"  LED {row:3d}-{row + 7:3d} (offset {row * 3:3d}): " +
                     " ".join(bytes(buf.color(i)).hex().upper() for i in range(row, row + 8)))
    return "\n".join(lines)


def format_keys(buf: RgbBuffer) -> str:
    lines = ["Known keys (offset from docs/key_mapping.md; 'confirmed' = key_mapping.physically_confirmed):"]
    for k in sorted(KEYS.values(), key=lambda k: k.offset):
        lines.append(f"  {k.name:6s} offset {k.offset:3d}  LED {k.led:3d}  #{bytes(buf.color(k.led)).hex().upper()}"
                     f"  {'confirmed' if k.physically_confirmed else 'capture-supported only'}")
    return "\n".join(lines)


def format_diag(diag: list[dict]) -> str:
    lines = ["Packet-level diagnostics (hid.write return incl. report-ID byte; reply_len as returned by hid.read):"]
    for d in diag:
        lines.append(f"  #{d['n']:02d} {d['cmd']}  buf_len={d['buf_len']} write_ret={d['write_ret']} "
                     f"reply_len={d['reply_len']} elapsed_ms={d['elapsed_ms']} timeout_ms={d['timeout_ms']}  -> {d['outcome']}")
    return "\n".join(lines)


def _say(*args) -> None:
    print(*args, flush=True)            # flush: a hang must never hide the last progress line in a buffer


def run_stage0(transport: Mi01Transport, backup_dir: Path, out=_say) -> dict:
    """Send the read group over an OPEN transport, reconstruct, back up, display. Never closes (caller does)."""
    step = read_state_step()
    validate_step(step.kind, step.packets, STAGE0_ALLOWED)
    out(f"  [diag] stale-input check START (poll {DRAIN_POLL_MS} ms, max reports {DRAIN_MAX_REPORTS}, "
        f"deadline {DRAIN_DEADLINE_S} s; every read has a positive timeout)")
    try:
        stale = transport.drain_stale()                # read-only: discards pending input reports, strictly bounded
    finally:
        i = transport.drain_info or {}
        out(f"  [diag] stale-input check END: {i.get('outcome')} pending={i.get('pending')} reads={i.get('reads')} "
            f"elapsed_ms={i.get('elapsed_ms')}")
    if stale:
        raise TransportError(f"{stale} input report(s) were already pending: another program may be using the keyboard")
    replies = []
    for i, pkt in enumerate(step.packets, 1):          # exactly 11 exchanges, in order, no retry
        out(f"  sending {i:02d}/{len(step.packets)}  AA {pkt[1]:02X}")
        replies.append(transport.exchange(pkt))
    settings = settings_payload(replies[1:3])
    base = RgbBuffer(rgb_payload(replies[3:10]))
    backup = save_backup(backup_dir, base, settings)
    diag_path = backup.with_name(backup.stem.replace("rgb_backup", "stage0_diag") + ".txt")
    diag_path.write_text(format_diag(transport.diag) + "\n", encoding="utf-8")
    out(f"\nBackup written: {backup}\nDiagnostics:   {diag_path}\n")
    out(format_diag(transport.diag))
    out("\n" + format_keys(base) + "\n")
    out(format_buffer(base))
    out(f"\nSettings block (AA 14, 64 B): {settings.hex()}")
    return {"base": base, "settings": settings, "backup": backup, "diag": diag_path}


def main(argv=None, hid_module=None) -> int:   # hid_module: tests only (a fake); None = real hid, lazy import
    argv = list(sys.argv[1:] if argv is None else argv)
    live = "--live" in argv
    unknown = [a for a in argv if a != "--live"]
    if unknown:
        print(f"unknown argument(s): {unknown}. Only --live is accepted.")
        return 2
    step = read_state_step("STAGE 0: READ current state (read-only)")
    _say(render_plan([step]))
    if not live:
        print("DRY RUN: nothing was sent and no device was opened. Add --live only after the user has approved running Stage 0.")
        return 0
    if input("Type exactly 'HUB CLOSED' to confirm URX HUB is fully closed (also in the tray): ").strip() != "HUB CLOSED":
        print("Aborted: nothing sent.")
        return 1
    want = f"SEND {step.digest}"
    if input(f"Type exactly '{want}' to open MI_01 and send these 11 read packets: ").strip() != want:
        print("Aborted: nothing sent.")
        return 1
    t = make_transport(hid_module)
    try:
        _say("Opening MI_01 ...")
        info = t.open()
        _say(f"Opened: {info.get('path')!r}  interface={info.get('interface_number')} "
              f"usage_page=0x{info.get('usage_page'):04X} usage=0x{info.get('usage'):04X}")
        run_stage0(t, BACKUP_DIR)
        return 0
    except KeyboardInterrupt:
        _say("\nINTERRUPTED by Ctrl+C: stopping; nothing further is sent, no retry.")
        return 130
    except (TransportError, ProtocolError, OSError) as e:
        _say(f"\nSTOPPED (nothing further is sent, no retry): {e}")
        if t.diag:
            _say(format_diag(t.diag))
        return 1
    finally:
        try:
            t.close()
            _say("HID device closed.")
        except BaseException as e:      # a failing close must not mask the real outcome
            _say(f"WARNING: closing the HID device failed: {type(e).__name__}: {e}")


if __name__ == "__main__":
    sys.exit(main())
