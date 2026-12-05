import glob
from pathlib import Path

import pytest

from analysis.pcap_parser import read_pcapng
from analysis.rgb_reconstructor import PID, VID, find_devices
from src import protocol as P
from src.rgb_buffer import RgbBuffer, parse_hex_color

CAP = Path(__file__).resolve().parent.parent / "captures"
HUB = CAP / "URX_ENUM_AND_ESC_HUB.pcapng"
needs = pytest.mark.skipif(not HUB.exists(), reason="capture not present")


def hub_packets():
    pk = read_pcapng(HUB)
    kb = [d for d in find_devices(pk) if (d.vid, d.pid) == (VID, PID)][0]
    ep = [x for x in pk if x.device == kb.device and x.transfer == 1 and x.data and x.endpoint in (3, 0x82)
          and (x.host_to_device_data or x.info & 1)]
    return [bytes(x.data) for x in ep if x.endpoint == 3], [bytes(x.data) for x in ep if x.endpoint == 0x82]


# ---------------------------------------------------------------- construction == captured bytes
@needs
def test_control_packets_match_capture():
    outs, _ = hub_packets()
    assert P.control_packet(P.CMD_BEGIN) == next(p for p in outs if p[1] == 0x10)
    assert P.control_packet(P.CMD_END) == next(p for p in outs if p[1] == 0x11)


@needs
def test_read_packets_match_capture():
    outs, _ = hub_packets()
    assert P.read_packets(P.CMD_READ_SETTINGS) == [p for p in outs if p[1] == 0x14][:2]
    assert P.read_packets(P.CMD_READ_RGB) == [p for p in outs if p[1] == 0x22]


@needs
def test_rgb_write_packets_rebuild_captured_aa23_exactly():
    outs, _ = hub_packets()
    cap = [p for p in outs if p[1] == 0x23]
    assert len(cap) == 7
    buf = P.rgb_payload(cap)
    assert P.write_rgb_packets(buf) == cap
    assert buf[:3] == bytes([0x80, 0x00, 0xFF])


@needs
def test_commit_packets_rebuild_captured_aa15_exactly():
    outs, ins = hub_packets()
    blob = P.settings_payload([p for p in ins if p[1] == 0x14][:2])
    assert P.settings_commit_packets(blob) == [p for p in outs if p[1] == 0x15]


@needs
def test_every_captured_hub_group_passes_step_validation():
    outs, _ = hub_packets()
    by = lambda c: [p for p in outs if p[1] == c]
    P.validate_step("write_rgb", [by(0x10)[2], *by(0x14)[-2:], *by(0x23), by(0x11)[-3]], P.ALLOWED_DEFAULT)
    P.validate_step("read_state", [by(0x10)[1], *by(0x14)[4:6], *by(0x22), by(0x11)[1]])


@needs
def test_reply_rule_holds_for_every_captured_pair_of_commands_we_use():
    used = {0x10, 0x11, 0x14, 0x15, 0x22, 0x23}
    n = 0
    for f in sorted(glob.glob(str(CAP / "*.pcapng"))):
        pk = read_pcapng(f)
        kb = [d for d in find_devices(pk) if (d.vid, d.pid) == (VID, PID)][0]
        ep = [x for x in pk if x.device == kb.device and x.transfer == 1 and x.data and x.endpoint in (3, 0x82)
              and (x.host_to_device_data or x.info & 1)]
        o = [bytes(x.data) for x in ep if x.endpoint == 3]
        i = [bytes(x.data) for x in ep if x.endpoint == 0x82]
        if len(o) != len(i):          # the aborted Esc test has unanswered requests
            continue
        for a, b in zip(o, i):
            if a[1] in used:
                P.validate_response(a, b)
                n += 1
    assert n > 300       # 346 request/reply pairs of the commands we use across the 16 captures


# ---------------------------------------------------------------- validation (negative cases)
def good():
    return P.write_rgb_packets(bytes(range(256)) + bytes(128))


def test_layout_is_seven_chunks():
    assert P.RGB_LAYOUT == [(0, 56), (56, 56), (112, 56), (168, 56), (224, 56), (280, 56), (336, 48)]
    assert P.SETTINGS_LAYOUT == [(0, 56), (56, 8)]


@pytest.mark.parametrize("mutate", [
    lambda p: p[:63],                              # too short
    lambda p: b"\x00" + p,                         # report-ID byte included by mistake (65 bytes)
    lambda p: b"\xAB" + p[1:],                     # wrong magic
    lambda p: p[:1] + b"\x30" + p[2:],             # command not on allow-list
    lambda p: p[:2] + b"\x01\x00" + p[4:],         # offset not a known chunk start
    lambda p: p[:4] + b"\x10\x00" + p[6:],         # length not matching layout
    lambda p: p[:6] + b"\x01" + p[7:],             # header byte 6 set
    lambda p: p[:7] + b"\x55" + p[8:],             # header byte 7 set in a request
])
def test_bad_write_packets_rejected(mutate):
    with pytest.raises(P.ProtocolError):
        P.validate_packet(mutate(good()[0]))


def test_nonzero_padding_rejected():
    last = bytearray(good()[-1])
    last[63] = 1                                    # last chunk declares 48 payload bytes
    with pytest.raises(P.ProtocolError):
        P.validate_packet(bytes(last))


def test_read_with_payload_rejected():
    r = bytearray(P.read_packets(P.CMD_READ_RGB)[0])
    r[8] = 1
    with pytest.raises(P.ProtocolError):
        P.validate_packet(bytes(r))


def test_control_with_garbage_rejected():
    with pytest.raises(P.ProtocolError):
        P.validate_packet(bytes([0xAA, 0x10, 0, 0, 0, 0, 0, 0, 1]) + bytes(55))


def test_aa15_blocked_unless_enabled():
    pkts = P.settings_commit_packets(bytes(64))
    with pytest.raises(P.ProtocolError):
        P.validate_packet(pkts[0])
    assert P.validate_packet(pkts[0], P.ALLOWED_WITH_COMMIT) == 0x15


@pytest.mark.parametrize("cmd", [0x12, 0x1A, 0x32, 0x34, 0x3C, 0x3D, 0x3E, 0x00, 0x01, 0x55, 0xFF])
def test_other_commands_never_allowed(cmd):
    pkt = bytes([0xAA, cmd]) + bytes(62)
    for allow in (P.ALLOWED_DEFAULT, P.ALLOWED_WITH_COMMIT):
        with pytest.raises(P.ProtocolError):
            P.validate_packet(pkt, allow)


def test_step_validation_requires_exact_shape_and_order():
    pk = [P.control_packet(0x10), *P.read_packets(0x14), *good(), P.control_packet(0x11)]
    P.validate_step("write_rgb", pk)
    with pytest.raises(P.ProtocolError):
        P.validate_step("write_rgb", pk[:-1])                          # missing AA 11
    swapped = pk[:3] + [pk[4], pk[3]] + pk[5:]
    with pytest.raises(P.ProtocolError):
        P.validate_step("write_rgb", swapped)                          # chunks out of order
    with pytest.raises(P.ProtocolError):
        P.validate_step("write_rgb", pk[:3] + good()[:6] + pk[10:])    # only 6 chunks


def test_builders_reject_wrong_sizes():
    with pytest.raises(P.ProtocolError):
        P.write_rgb_packets(bytes(383))
    with pytest.raises(P.ProtocolError):
        P.chunk_packet(P.CMD_WRITE_RGB, 0, bytes(57))
    with pytest.raises(P.ProtocolError):
        P.settings_commit_packets(bytes([0, 1]) + bytes(62))           # byte 1 already set: state unexpected


def test_response_validation():
    req = good()[0]
    ok = req[:7] + b"\x55" + req[8:]
    P.validate_response(req, ok)
    for bad in (ok[:63], b"\x00" * 64, req, ok[:8] + bytes(56), ok[:3] + b"\x01" + ok[4:]):
        with pytest.raises(P.ProtocolError):
            P.validate_response(req, bad)
    with pytest.raises(P.ProtocolError):                              # 0x0F is what AA 3C replies use: never accepted here
        P.validate_response(req, req[:7] + b"\x0f" + req[8:])


# ---------------------------------------------------------------- RGB buffer
def test_with_color_preserves_everything_else():
    b = RgbBuffer(bytes(range(256)) + bytes(range(128)))
    n = b.with_color(0, (0x80, 0, 0xFF))
    assert n.changed_leds(b) == [0] and n.color(0) == (0x80, 0, 0xFF)
    assert n.data[3:] == b.data[3:]
    assert b.data[:3] == bytes([0, 1, 2])                              # original untouched (immutable)


def test_buffer_bounds_and_colour_parsing():
    b = RgbBuffer(bytes(384))
    with pytest.raises(P.ProtocolError):
        b.with_color(128, (0, 0, 0))
    with pytest.raises(P.ProtocolError):
        b.with_color(0, (0, 0, 256))
    with pytest.raises(P.ProtocolError):
        RgbBuffer(bytes(383))
    assert parse_hex_color("#8000ff") == (0x80, 0, 0xFF)
    for bad in ("80", "GG0000", "12345678"):
        with pytest.raises(P.ProtocolError):
            parse_hex_color(bad)
