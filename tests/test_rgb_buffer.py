import struct
from pathlib import Path

import pytest

from analysis.buffer_diff import changed_bytes, changed_triplets
from analysis.pcap_parser import read_pcapng
from analysis.rgb_reconstructor import DeviceId, build_transactions, find_keyboard, hex_color, triplets
from tests.test_pcap_parser import make_pcapng, usbpcap_frame

CAP = Path(__file__).resolve().parent.parent / "captures"
KB = DeviceId(2, 9, 0x36B0, 0x3021, 0)


def chunk_pkt(off: int, payload: bytes, length: int | None = None) -> bytes:
    length = len(payload) if length is None else length
    data = b"\xaa\x23" + struct.pack("<HH", off, length) + b"\0\0" + payload
    return usbpcap_frame(9, 0x03, 1, 0, data.ljust(64, b"\0"))


def txs_from(frames, tmp_path):
    f = tmp_path / "s.pcapng"
    f.write_bytes(make_pcapng(frames))
    return build_transactions(read_pcapng(f), KB)


def test_reassembles_in_order_and_out_of_order(tmp_path):
    a, b = bytes(range(56)), bytes(range(100, 148))
    (t,) = txs_from([chunk_pkt(0, a), chunk_pkt(56, b)], tmp_path)
    assert bytes(t.buffer) == a + b and not t.problems
    (t2,) = txs_from([chunk_pkt(56, b), chunk_pkt(0, a)], tmp_path)
    assert bytes(t2.buffer) == a + b
    assert any("ascending" in p for p in t2.problems)  # flagged, not silently accepted


def test_gap_is_reported(tmp_path):
    (t,) = txs_from([chunk_pkt(0, b"\1" * 56), chunk_pkt(112, b"\2" * 56)], tmp_path)
    assert any("gaps" in p for p in t.problems)


def test_other_command_splits_transactions(tmp_path):
    other = usbpcap_frame(9, 0x03, 1, 0, b"\xaa\x11".ljust(64, b"\0"))
    txs = txs_from([chunk_pkt(0, b"\1" * 56), other, chunk_pkt(0, b"\2" * 56)], tmp_path)
    assert len(txs) == 2


def test_triplet_diff_and_hex():
    a = bytes([254] * 9)
    b = bytearray(a)
    b[3:6] = b"\xff\x55\x00"
    tc, left = changed_triplets(a, bytes(b))
    assert [(t.offset, hex_color(t.new)) for t in tc] == [(3, "#FF5500")] and not left
    assert len(changed_bytes(a, bytes(b))) == 3
    assert triplets(bytes(b))[1] == (255, 85, 0)


needs = pytest.mark.skipif(not (CAP / "E_GREEN.pcapng").exists(), reason="capture not present")


def _final(name):
    pk = read_pcapng(CAP / f"{name}.pcapng")
    t = [x for x in build_transactions(pk, find_keyboard(pk)) if x.size == 384][-1]
    return bytes(t.buffer)


@needs
def test_real_buffer_is_384_bytes_seven_chunks():
    pk = read_pcapng(CAP / "E_GREEN.pcapng")
    (t,) = build_transactions(pk, find_keyboard(pk))
    assert t.size == 384 and len(t.chunks) == 7 and not t.problems
    assert [(c.offset, c.length) for c in t.chunks] == [(o, 56) for o in range(0, 336, 56)] + [(336, 48)]


@needs
def test_real_consecutive_captures_differ_by_one_triplet():
    tc, left = changed_triplets(_final("D_RED"), _final("F_YELLOW"))
    assert [(t.offset, hex_color(t.new)) for t in tc] == [(144, "#FFAA00")] and not left


@needs
def test_real_esc_is_first_triplet():
    pk = read_pcapng(CAP / "URX_ESC_RGB_TEST.pcapng")
    txs = build_transactions(pk, find_keyboard(pk))
    assert [tuple(t.buffer[:3]) for t in txs][1:] == [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    assert all(t.chunks[0].offset == 0 for t in txs)
