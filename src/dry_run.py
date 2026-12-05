"""Dry-run CLI: prints the exact packets of a single-key update WITHOUT sending anything.

    python -I src/dry_run.py --key Esc --color 00FF00 [--include-commit] [--verify] [--out docs/phase4_dryrun.md]

The base buffer is an OFFLINE FIXTURE (the AA 22 read-back and AA 14 block from captures/URX_ENUM_AND_ESC_HUB.pcapng,
i.e. the keyboard state *before* the Esc change in that session). A live run reads the real state instead, so the
AA 23 payload of a live run differs; every header and every request packet shown here is exact.

This module never imports `hid` and has no way to send anything.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.controller import plan_dry_run, render_plan  # noqa: E402
from src.protocol import rgb_payload, settings_payload  # noqa: E402
from src.rgb_buffer import RgbBuffer, parse_hex_color  # noqa: E402


def load_fixture() -> tuple[RgbBuffer, bytes]:
    from analysis.pcap_parser import read_pcapng
    from analysis.rgb_reconstructor import VID, PID, find_devices
    pk = read_pcapng(ROOT / "captures" / "URX_ENUM_AND_ESC_HUB.pcapng")
    kb = [d for d in find_devices(pk) if (d.vid, d.pid) == (VID, PID)][0]
    ins = [x.data for x in pk if x.device == kb.device and x.transfer == 1 and x.endpoint == 0x82 and x.info & 1 and x.data]
    rgb = rgb_payload([d for d in ins if d[1] == 0x22][:7])
    blob = settings_payload([d for d in ins if d[1] == 0x14][:2])
    return RgbBuffer(rgb), blob


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--key", default="Esc")
    ap.add_argument("--color", default="00FF00", help="RRGGBB")
    ap.add_argument("--include-commit", action="store_true", help="also show the optional AA 15 group")
    ap.add_argument("--verify", action="store_true", help="also show the optional read-back group")
    ap.add_argument("--out", help="also write the output to this file")
    a = ap.parse_args(argv)
    base, blob = load_fixture()
    rgb = parse_hex_color(a.color)
    steps = plan_dry_run(base, a.key, rgb, a.include_commit, a.verify, blob)
    text = (f"DRY RUN: nothing is sent. key={a.key} colour=#{a.color.upper().lstrip('#')} "
            f"base=offline fixture (Esc currently {bytes(base.color(0)).hex().upper()} in the fixture)\n\n" + render_plan(steps))
    print(text)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
