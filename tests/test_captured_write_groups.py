"""Phase 5 readiness: the proposed write group (AA 10, AA 14 x2, AA 23 x7, AA 11) equals, byte for byte, every
complete write group in the original captures, and every captured AA 23 reply echoes its request. Offline, read-only
(captures are opened 'rb' by the parser)."""
from pathlib import Path

from analysis.pcap_parser import read_pcapng
from analysis.rgb_reconstructor import find_keyboard
from src.controller import write_rgb_step
from src.protocol import rgb_payload
from src.rgb_buffer import RgbBuffer

CAP = Path(__file__).resolve().parent.parent / "captures"
ABORTED = {"URX_ESC_RGB_TEST.pcapng"}          # aborted capture: only 1 AA 23 chunk per attempt


def _groups():
    for f in sorted(CAP.glob("*.pcapng")):
        if f.name in ABORTED or f.name.startswith("ONBOARD"):
            continue
        pk = read_pcapng(f)
        kb = find_keyboard(pk)
        ev = [p for p in pk if p.device == kb.device and p.data[:1] == b"\xaa" and len(p.data) == 64]
        outs = [p for p in ev if p.endpoint == 0x03]
        ins = [p for p in ev if p.endpoint == 0x82]
        cm = [p.data[1] for p in outs]
        i = 0
        while i < len(outs):
            if cm[i] == 0x23 and cm[i - 1] != 0x23:
                e = i
                while e < len(outs) and cm[e] == 0x23:
                    e += 1
                yield f.name, outs[i - 3:e + 1], outs[i:e], ins
                i = e
            else:
                i += 1


def test_write_group_matches_every_captured_group_byte_for_byte():
    n = 0
    for name, group, chunks, _ in _groups():
        assert [p.data[1] for p in group] == [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11], name
        built = write_rgb_step(RgbBuffer(rgb_payload([p.data for p in chunks]))).packets
        assert [bytes(p.data) for p in group] == built, name
        n += 1
    assert n >= 15


def test_every_captured_aa23_reply_echoes_request():
    n = 0
    for name, _, chunks, ins in _groups():
        for o in chunks:
            r = next(p for p in ins if p.index > o.index)
            assert r.data[:7] == o.data[:7] and r.data[7] == 0x55 and r.data[8:] == o.data[8:], name
            n += 1
    assert n >= 100
