"""Stage 0 (read-only first contact) is tested ONLY against a simulated keyboard. No hid module, no hardware."""
import subprocess
import sys
from pathlib import Path

import pytest

from src import live_stage0 as S
from src import protocol as P
from src.hid_device import Mi01Transport, TransportError
from src.protocol import write_rgb_packets
from tests.test_controller import FakeDevice

ROOT = Path(__file__).resolve().parent.parent


def fake_transport(fault=None):
    rgb = bytes([(i * 7) % 251 for i in range(384)])
    dev = FakeDevice(rgb, bytes([0, 0, 0xFD, 0x78, 3] + list(range(59))), fault)
    t = S.make_transport(hid_module=object())
    t._dev = dev
    return t, dev, rgb


def test_stage0_sends_exactly_the_eleven_read_packets_and_backs_up(tmp_path):
    t, dev, rgb = fake_transport()
    lines = []
    res = S.run_stage0(t, tmp_path, out=lines.append)
    cmds = [w[2] for w in dev.written]
    assert cmds == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]
    assert all(w[0] == 0 and len(w) == 65 for w in dev.written)
    assert not {0x23, 0x15} & set(cmds)
    assert all(not any(w[9:]) for w in dev.written)                 # every host payload is zero
    assert res["base"].data == rgb and res["backup"].exists() and res["diag"].exists()
    text = "\n".join(lines)
    assert "write_ret=65" in text and "reply_len=64" in text and "#" in text
    assert "A      offset 135" in text and "Esc    offset   0" in text
    assert [d["outcome"] for d in t.diag] == ["ok"] * 11


def test_stage0_transport_refuses_every_write_command(tmp_path):
    t, dev, rgb = fake_transport()
    for pkt in write_rgb_packets(rgb):
        with pytest.raises(P.ProtocolError):
            t.exchange(pkt)
    with pytest.raises(P.ProtocolError):
        t.exchange(P.settings_commit_packets(bytes(64))[0])
    assert dev.written == []
    assert S.STAGE0_ALLOWED == {0x10, 0x11, 0x14, 0x22}
    assert not hasattr(S, "write_rgb_packets") and not hasattr(S, "write_rgb_step")


def test_stage0_packet_cap_is_exactly_eleven(tmp_path):
    t, dev, _ = fake_transport()
    S.run_stage0(t, tmp_path, out=lambda *_: None)
    with pytest.raises(TransportError):
        t.exchange(P.control_packet(P.CMD_BEGIN))
    assert len(dev.written) == 11


@pytest.mark.parametrize("fault,needle", [({"drop_after": 4}, "timeout"), ({"short_write_at": 2}, "short"),
                                          ({"bad_reply_at": 5}, "unexpected reply")])
def test_stage0_stops_at_first_anomaly_without_retry(tmp_path, fault, needle):
    t, dev, _ = fake_transport(fault)
    with pytest.raises(TransportError, match=needle):
        S.run_stage0(t, tmp_path, out=lambda *_: None)
    n_at_fault = {"timeout": 5, "short": 3, "unexpected": 6}[next(k for k in ("timeout", "short", "unexpected") if k in needle)]
    assert len(dev.written) == n_at_fault                           # nothing sent after the failing packet, no retry
    assert not list(tmp_path.iterdir())                             # no backup from an incomplete read
    assert t.diag[-1]["outcome"] != "ok"


def test_stage0_diag_records_short_write_and_timeout(tmp_path):
    t, dev, _ = fake_transport({"short_write_at": 0})
    with pytest.raises(TransportError):
        t.exchange(P.control_packet(P.CMD_BEGIN))
    assert t.diag[0]["write_ret"] == -1 and "SHORT" in t.diag[0]["outcome"]


def test_stale_input_aborts_before_any_packet(tmp_path):
    t, dev, _ = fake_transport()
    dev.queue.append(bytes(64))
    with pytest.raises(TransportError, match="already pending"):
        S.run_stage0(t, tmp_path, out=lambda *_: None)
    assert dev.written == []


def test_default_mode_is_dry_and_imports_no_hid():
    code = ("import sys; sys.path.insert(0,'.'); import src.live_stage0 as s;"
            "assert 'hid' not in sys.modules; assert s.main([])==0; assert 'hid' not in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout and "DRY RUN" in r.stdout, r.stderr


def test_live_mode_needs_both_typed_confirmations_before_opening(monkeypatch):
    opened = []
    monkeypatch.setattr(Mi01Transport, "open", lambda self: opened.append(1))
    for answers in (["no"], ["HUB CLOSED", "SEND 00000000"]):
        it = iter(answers)
        monkeypatch.setattr("builtins.input", lambda *_: next(it))
        assert S.main(["--live"]) == 1
    assert opened == []
    assert S.main(["--bogus"]) == 2
