"""H4.0: read-only scan of the existing captures for the SHAPES of the AA 10 ... AA 11 command groups HUB sends.

Question: is a "bare AA 22" read (no AA 14, or no AA 10/AA 11 bracket) supported by recorded evidence, or is the validated 11-packet
read group (AA 10, AA 14 x2, AA 22 x7, AA 11) the only shape ever observed?

Offline and read-only: captures are opened through `analysis.pcap_parser.read_pcapng` (binary read); nothing is written anywhere,
the result is printed. Only OUT packets (host -> keyboard) whose first byte is 0xAA and whose length is 64 are considered, split per
OUT endpoint (the validated RGB protocol lives on one endpoint; other 0xAA commands on other endpoints are listed but not interpreted).
A group is the run of commands between an AA 10 and the next AA 11. Run:
    python -I -c "import sys; sys.path.insert(0,'.'); from analysis.scan_read_groups import main; main()"
"""
from __future__ import annotations

import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .pcap_parser import read_pcapng
from .rgb_reconstructor import find_keyboard, keyboard_out_packets

ROOT = Path(__file__).resolve().parent.parent
CAPTURES = ROOT / "captures"
NAMES = {0x10: "10", 0x11: "11", 0x14: "14", 0x15: "15", 0x22: "22", 0x23: "23"}   # the commands of the validated protocol


def vendor_commands(path: Path) -> list[tuple[int, int, int, int, int]] | None:
    """(packet index, command, offset, length, OUT endpoint) for every 64-byte 0xAA OUT packet, in capture order; None if no keyboard."""
    pk = read_pcapng(path)
    kb = find_keyboard(pk)
    if kb is None:
        return None
    out = []
    for p in keyboard_out_packets(pk, kb):
        d = p.data
        if len(d) == 64 and d[0] == 0xAA:
            off, ln = struct.unpack_from("<HH", d, 2)
            out.append((p.index, d[1], off, ln, p.endpoint))
    return out


def shape(group) -> str:
    """Run-length description, e.g. '10 14x2 22x7 11' (commands outside the validated set are shown as 0xNN)."""
    parts, last, n = [], None, 0
    for c in [g[1] for g in group] + [None]:
        if c == last:
            n += 1
            continue
        if last is not None:
            parts.append(NAMES.get(last, f"0x{last:02x}") + (f"x{n}" if n > 1 else ""))
        last, n = c, 1
    return " ".join(parts)


def split_groups(cmds):
    """Complete groups (AA 10 ... AA 11) and the leftovers (a command outside any bracket, a re-opened or never-closed group)."""
    groups, stray, cur = [], [], None
    for c in cmds:
        if c[1] == 0x10:
            if cur is not None:
                stray.append(("AA 10 inside an open group", cur))
            cur = [c]
        elif cur is None:
            stray.append(("outside any bracket", [c]))
        else:
            cur.append(c)
            if c[1] == 0x11:
                groups.append(cur)
                cur = None
    if cur is not None:
        stray.append(("group never closed by AA 11", cur))
    return groups, stray


def scan() -> dict:
    shapes: Counter = Counter()
    where: dict = defaultdict(set)
    cmd_table: Counter = Counter()
    strays, scanned, skipped = [], [], []
    for path in sorted(CAPTURES.glob("*.pcapng")):
        cmds = vendor_commands(path)
        if cmds is None:
            skipped.append(path.name)
            continue
        groups, stray = [], []
        for ep in sorted({c[4] for c in cmds}):
            ep_cmds = [c for c in cmds if c[4] == ep]
            for c in ep_cmds:
                cmd_table[(ep, c[1])] += 1
            g, st = split_groups(ep_cmds)
            groups += g
            stray += [(why, x, ep) for why, x in st]
        scanned.append((path.name, len(cmds), len(groups)))
        for g in groups:
            key = (g[0][4], shape(g))
            shapes[key] += 1
            where[key].add(path.name)
        for why, g, ep in stray:
            strays.append((path.name, why, ep, shape(g), g[0][0]))
    return {"shapes": shapes, "where": where, "cmd_table": cmd_table, "strays": strays, "scanned": scanned, "skipped": skipped}


def main(out=print) -> int:
    r = scan()
    out(f"captures scanned: {len(r['scanned'])}, without a keyboard: {r['skipped'] or 'none'}")
    for n, c, g in r["scanned"]:
        out(f"  {n}: {c} 0xAA OUT packets, {g} complete AA 10..AA 11 groups")
    out("\n0xAA OUT packets by (OUT endpoint, command byte), all captures:")
    for (ep, c), n in sorted(r["cmd_table"].items()):
        out(f"  endpoint 0x{ep:02X}  AA {c:02X}: {n}" + ("" if c in NAMES else "   (not a command of the validated protocol)"))
    out("\ncomplete group shapes (AA 10 ... AA 11), all captures:")
    for (ep, s), n in r["shapes"].most_common():
        out(f"  {n:4d} x  endpoint 0x{ep:02X}  [{s}]   in {len(r['where'][(ep, s)])} file(s)")
    out("\nleftovers (command outside a complete bracket / group not closed):")
    validated_only = [x for x in r["strays"] if all(t.split("x")[0] in NAMES.values() for t in x[3].split())]
    out(f"  {len(r['strays'])} leftovers in total; {len(validated_only)} consist only of validated commands:")
    for name, why, ep, s, idx in validated_only:
        out(f"    {name}: packet {idx}: endpoint 0x{ep:02X}: {why}: [{s}]")
    reads = sorted({s for (_, s) in r["shapes"] if any(t.startswith("22") for t in s.split())})
    bare = [s for s in reads if not any(t.startswith("14") for t in s.split())]
    loose22 = [(n, i) for n, _, _, s, i in r["strays"] if any(t.startswith("22") for t in s.split())]
    out(f"\ncomplete groups containing AA 22: {reads}")
    out(f"complete groups with AA 22 but WITHOUT AA 14: {bare or 'none'}")
    out(f"AA 22 requests outside a complete group: {loose22 or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
