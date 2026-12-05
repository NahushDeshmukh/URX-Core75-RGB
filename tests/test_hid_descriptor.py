from pathlib import Path

import pytest

from analysis.hid_descriptor import decode, get_hid_report_descriptors, report_summary
from analysis.pcap_parser import read_pcapng
from analysis.rgb_reconstructor import VID, PID, build_transactions, find_devices

CAP = Path(__file__).resolve().parent.parent / "captures"
MI01 = bytes.fromhex("0660ff0961a1010962150026ff0095407508810209631500"
                     "26ff00954075089102c0")


def test_decode_mi01_descriptor():
    s = report_summary(MI01)
    assert s["top"] == (0xFF60, 0x61)
    assert s["bytes"] == {("input", 0): 64, ("output", 0): 64}


def test_decode_consumes_every_byte():
    assert sum(len(i.raw) for i in decode(MI01)) == len(MI01) == 34


needs = pytest.mark.skipif(not (CAP / "URX_ENUM_AND_ESC_HUB.pcapng").exists(), reason="capture not present")


@needs
def test_real_capture_descriptor_matches_synthetic():
    pk = read_pcapng(CAP / "URX_ENUM_AND_ESC_HUB.pcapng")
    kb = [d for d in find_devices(pk) if (d.vid, d.pid) == (VID, PID)][0]
    assert get_hid_report_descriptors(pk, kb)[1][0] == MI01


@needs
def test_real_esc_update_is_full_buffer_with_expected_colour():
    pk = read_pcapng(CAP / "URX_ENUM_AND_ESC_HUB.pcapng")
    kb = [d for d in find_devices(pk) if (d.vid, d.pid) == (VID, PID)][0]
    txs = build_transactions(pk, kb)
    assert len(txs) == 1 and txs[0].size == 384 and len(txs[0].chunks) == 7 and not txs[0].problems
    assert bytes(txs[0].buffer[:3]) == bytes([0x80, 0x00, 0xFF])
