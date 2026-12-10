"""H4.0: the capture scan that decides whether a bare AA 22 read is supported by recorded evidence (it is NOT).
Read-only: the captures are only opened for reading, and a test pins their hashes unchanged around the scan."""
import hashlib
from pathlib import Path

from analysis.scan_read_groups import CAPTURES, scan, shape, split_groups

READ_SHAPE = "10 14x2 22x7 11"


def _hashes():
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(CAPTURES.glob("*.pcapng"))}


def test_the_only_complete_group_containing_aa22_is_the_validated_11_packet_read():
    before = _hashes()
    r = scan()
    assert _hashes() == before                                           # the scan changed nothing
    with_22 = {(ep, s) for (ep, s) in r["shapes"] if any(t.startswith("22") for t in s.split())}
    assert {s for _, s in with_22} == {READ_SHAPE}                       # no AA 22 group of any other shape was ever captured
    assert sum(n for (ep, s), n in r["shapes"].items() if s == READ_SHAPE) == 4
    assert all(ep == 0x03 for ep, _ in with_22)                          # all on the MI_01 OUT endpoint


def test_no_aa22_request_exists_outside_a_complete_group_and_none_lacks_aa14():
    r = scan()
    assert not [x for x in r["strays"] if any(t.startswith("22") for t in x[3].split())]
    assert all("14x2" in s for (_, s) in r["shapes"] if "22" in s.split()[1:-1] or "22x7" in s)


def test_every_aa22_packet_in_all_captures_belongs_to_one_of_those_groups():
    r = scan()
    total_22 = sum(n for (ep, c), n in r["cmd_table"].items() if c == 0x22)
    assert total_22 == 7 * 4                                              # 28 AA 22 packets = exactly four whole read groups


def test_shape_and_split_helpers_on_synthetic_sequences():
    seq = [(i, c, 0, 0, 3) for i, c in enumerate([0x10, 0x14, 0x14, 0x22, 0x22, 0x11, 0x22, 0x10, 0x22])]
    groups, stray = split_groups(seq)
    assert [shape(g) for g in groups] == ["10 14x2 22x2 11"]
    assert [why for why, _ in stray] == ["outside any bracket", "group never closed by AA 11"]
