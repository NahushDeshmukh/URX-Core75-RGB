import struct
from pathlib import Path

import pytest

from analysis.pcap_parser import PcapError, read_pcapng, sha256_file
from analysis.rgb_reconstructor import find_keyboard

CAP = Path(__file__).resolve().parent.parent / "captures"


def _block(btype: int, body: bytes) -> bytes:
    pad = (-len(body)) % 4
    total = 12 + len(body) + pad
    return struct.pack("<II", btype, total) + body + b"\0" * pad + struct.pack("<I", total)


def make_pcapng(frames: list[bytes], linktype: int = 249) -> bytes:
    shb = _block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    idb = _block(1, struct.pack("<HHI", linktype, 0, 0))
    epbs = b"".join(_block(6, struct.pack("<IIIII", 0, 0, i * 1000, len(f), len(f)) + f) for i, f in enumerate(frames))
    return shb + idb + epbs


def usbpcap_frame(device: int, endpoint: int, transfer: int, info: int, data: bytes, irp=1) -> bytes:
    hlen = 28 if transfer == 2 else 27
    hdr = struct.pack("<HQIHBHHBBI", hlen, irp, 0, 0, info, 2, device, endpoint, transfer, len(data))
    if transfer == 2:
        hdr += b"\x01"
    return hdr + data


def test_parses_synthetic_interrupt_out(tmp_path):
    f = tmp_path / "x.pcapng"
    f.write_bytes(make_pcapng([usbpcap_frame(9, 0x03, 1, 0, b"\xaa\x23" + b"\0" * 62)]))
    (p,) = read_pcapng(f)
    assert (p.device, p.endpoint, p.transfer, len(p.data)) == (9, 3, 1, 64)
    assert p.host_to_device_data and p.data[:2] == b"\xaa\x23"


def test_in_completion_is_not_host_to_device(tmp_path):
    f = tmp_path / "x.pcapng"
    f.write_bytes(make_pcapng([usbpcap_frame(9, 0x82, 1, 1, b"\xaa\x23")]))
    assert not read_pcapng(f)[0].host_to_device_data


def test_rejects_non_usb_linktype(tmp_path):
    f = tmp_path / "x.pcapng"
    f.write_bytes(make_pcapng([b"\0" * 30], linktype=1))
    with pytest.raises(PcapError):
        read_pcapng(f)


def test_rejects_garbage(tmp_path):
    f = tmp_path / "x.pcapng"
    f.write_bytes(b"not a pcap file at all")
    with pytest.raises(PcapError):
        read_pcapng(f)


def test_does_not_modify_input(tmp_path):
    f = tmp_path / "x.pcapng"
    f.write_bytes(make_pcapng([usbpcap_frame(9, 3, 1, 0, b"\xaa\x23")]))
    before = sha256_file(f)
    read_pcapng(f)
    assert sha256_file(f) == before


def test_keyboard_found_by_descriptor_not_address(tmp_path):
    desc = bytes.fromhex("1201100100000040b0362130040101020301")
    frames = [usbpcap_frame(7, 0x80, 2, 1, desc)]
    f = tmp_path / "x.pcapng"
    f.write_bytes(make_pcapng(frames))
    kb = find_keyboard(read_pcapng(f))
    assert kb is not None and kb.device == 7 and (kb.vid, kb.pid) == (0x36B0, 0x3021)


@pytest.mark.skipif(not (CAP / "E_GREEN.pcapng").exists(), reason="capture not present")
def test_real_capture_parses_and_finds_keyboard():
    pk = read_pcapng(CAP / "E_GREEN.pcapng")
    assert len(pk) > 1000
    kb = find_keyboard(pk)
    assert kb is not None and (kb.vid, kb.pid) == (0x36B0, 0x3021)
