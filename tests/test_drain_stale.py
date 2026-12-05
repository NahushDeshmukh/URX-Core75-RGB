"""Stale-input check + Ctrl+C / exception cleanup. Fake HID only: the real `hid` module is never imported or used.

Background (verified from cython-hidapi 0.15.0 hid.pyx and hidapi 0.15.0 windows/hid.c, see docs/phase5_readiness.md):
  read(n, timeout_ms>0)  -> hid_read_timeout(..., timeout_ms)  bounded
  read(n, timeout_ms<=0) -> hid_read(...) -> blocking mode: hid_read_timeout(..., -1) = INFINITE, inside a nogil call
The first hardware attempt hung because drain_stale() called read(65, 0) after set_nonblocking(0).
"""
import pytest

from src import hid_device as H
from src import live_stage0 as S
from src.hid_device import Mi01Transport, TransportError
from tests.test_controller import FakeDevice
from tests.test_hid_lifecycle import MI01, FakeHid, FakeHidDevice


class BlockedForever(AssertionError):
    pass


class ScriptedDevice:
    """Strict model of cython-hidapi read semantics + a scripted list of pending reports."""

    def __init__(self, pending=0, endless=False, read_exc=None):
        self.pending, self.endless, self.read_exc = pending, endless, read_exc
        self.read_calls = []

    def read(self, n, timeout_ms=0):
        self.read_calls.append((n, timeout_ms))
        if self.read_exc is not None:
            raise self.read_exc
        if self.endless or self.pending > 0:
            self.pending -= 0 if self.endless else 1
            return [0xAA] + [0] * 63
        if timeout_ms > 0:
            return []                      # nothing arrived within the timeout
        raise BlockedForever("read(timeout_ms<=0) with nothing pending blocks forever (hid_read, blocking mode)")

    def close(self): pass
    def write(self, b): return len(b)


def transport_with(dev):
    t = Mi01Transport(hid_module=object())
    t._dev = dev
    return t


# ------------------------------------------------------------------ stale-input check
def test_no_pending_reports():
    dev = ScriptedDevice()
    assert transport_with(dev).drain_stale() == 0
    assert dev.read_calls == [(65, H.DRAIN_POLL_MS)]                  # exactly one bounded poll


def test_one_pending_report():
    dev = ScriptedDevice(pending=1)
    assert transport_with(dev).drain_stale() == 1
    assert len(dev.read_calls) == 2 and all(t > 0 for _, t in dev.read_calls)


def test_multiple_pending_reports():
    dev = ScriptedDevice(pending=5)
    t = transport_with(dev)
    assert t.drain_stale() == 5
    assert len(dev.read_calls) == 6
    assert t.drain_info["outcome"] == "ok" and t.drain_info["pending"] == 5 and t.drain_info["reads"] == 6


def test_repeated_reports_hit_the_report_limit_and_terminate():
    dev = ScriptedDevice(endless=True)
    t = transport_with(dev)
    with pytest.raises(TransportError, match="keeps sending"):
        t.drain_stale()
    assert len(dev.read_calls) == H.DRAIN_MAX_REPORTS + 1            # hard bound on the number of reads
    assert "FAILED" in t.drain_info["outcome"]


def test_wall_clock_deadline_terminates_even_with_slow_reads(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(H.time, "monotonic", lambda: now[0])
    class SlowDev(ScriptedDevice):
        def read(self, n, timeout_ms=0):
            now[0] += 0.2                                             # every read 'takes' 200 ms
            return super().read(n, timeout_ms)
    dev = SlowDev(endless=True)
    with pytest.raises(TransportError, match="deadline"):
        transport_with(dev).drain_stale()
    assert len(dev.read_calls) <= 4                                   # 0.5 s deadline / 0.2 s per read


def test_timeout_behaviour_empty_read_ends_the_check():
    dev = ScriptedDevice()
    t = transport_with(dev)
    assert t.drain_stale(poll_ms=1) == 0 and dev.read_calls == [(65, 1)]


def test_exception_while_reading_propagates_and_is_recorded():
    dev = ScriptedDevice(read_exc=OSError("read error"))
    t = transport_with(dev)
    with pytest.raises(OSError, match="read error"):
        t.drain_stale()
    assert "FAILED: OSError" in t.drain_info["outcome"] and t.drain_info["elapsed_ms"] is not None


def test_keyboard_interrupt_while_reading_propagates():
    t = transport_with(ScriptedDevice(read_exc=KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        t.drain_stale()
    assert "KeyboardInterrupt" in t.drain_info["outcome"]


@pytest.mark.parametrize("bad", [0, -1, None, 1.5])
def test_read_with_zero_negative_or_non_int_timeout_is_refused_before_hid(bad):
    dev = ScriptedDevice()
    t = transport_with(dev)
    with pytest.raises(TransportError, match="refusing read"):
        t._read(bad)
    assert dev.read_calls == []                                       # the blocking call can never be reached


@pytest.mark.parametrize("bad", [0, -5, None])
def test_transport_rejects_non_positive_reply_timeout(bad):
    with pytest.raises(ValueError):
        Mi01Transport(hid_module=object(), timeout_ms=bad)


def test_drain_requires_open_transport():
    with pytest.raises(TransportError, match="not open"):
        Mi01Transport(hid_module=object()).drain_stale()


def test_old_behaviour_would_have_blocked_forever_in_the_model():
    """Documents the bug: the previous drain_stale() called read(65, 0) on an idle device."""
    with pytest.raises(BlockedForever):
        ScriptedDevice().read(65, 0)


def test_all_reads_in_a_full_stage0_run_use_positive_timeouts(tmp_path):
    rgb = bytes(range(256))[:384].ljust(384, b"\x01")
    dev = FakeDevice(rgb, bytes([0, 0, 0xFD, 0x78, 3] + list(range(59))))
    seen = []
    orig = dev.read
    dev.read = lambda n, timeout_ms=0: (seen.append(timeout_ms), orig(n, timeout_ms))[1]
    t = S.make_transport(hid_module=object())
    t._dev = dev
    S.run_stage0(t, tmp_path, out=lambda *_: None)
    assert seen and all(x > 0 for x in seen)
    assert seen[0] == H.DRAIN_POLL_MS and seen[1:] == [H.REPLY_TIMEOUT_MS] * 11


def test_diagnostics_are_printed_before_and_after_the_stale_check_and_before_sending(tmp_path):
    dev = FakeDevice(bytes(384), bytes(64))
    t = S.make_transport(hid_module=object())
    t._dev = dev
    lines = []
    S.run_stage0(t, tmp_path, out=lines.append)
    text = "\n".join(lines)
    i_start, i_end, i_send = (text.index(k) for k in ("stale-input check START", "stale-input check END", "sending 01/11"))
    assert i_start < i_end < i_send
    assert "END: ok pending=0 reads=1" in text


def test_end_diag_is_printed_even_when_the_check_fails(tmp_path):
    t = S.make_transport(hid_module=object())
    t._dev = ScriptedDevice(endless=True)
    lines = []
    with pytest.raises(TransportError):
        S.run_stage0(t, tmp_path, out=lines.append)
    text = "\n".join(lines)
    assert "stale-input check START" in text and "stale-input check END: FAILED" in text and "sending 01/11" not in text


# ------------------------------------------------------------------ main(): safe closure on every exit path
class RecordingDevice(FakeHidDevice):
    """Lifecycle fake (open/close tracking) with scripted behaviour in read/write."""

    def __init__(self, owner, behaviour, **kw):
        super().__init__(owner, **kw)
        self.b = behaviour

    def read(self, n, timeout_ms=0):
        return self.b.read(n, timeout_ms)

    def write(self, buf):
        return self.b.write(buf)


class HidWith(FakeHid):
    def __init__(self, behaviour):
        super().__init__()
        self.behaviour = behaviour

    def device(self):
        d = RecordingDevice(self, self.behaviour)
        self.created.append(d)
        return d


def run_main(monkeypatch, tmp_path, behaviour):
    monkeypatch.setattr(S, "BACKUP_DIR", tmp_path)
    answers = iter(["HUB CLOSED", f"SEND {S.read_state_step().digest}"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    hid = HidWith(behaviour)
    return S.main(["--live"], hid_module=hid), hid


def test_main_closes_device_when_stale_read_raises(monkeypatch, tmp_path, capsys):
    rc, hid = run_main(monkeypatch, tmp_path, ScriptedDevice(read_exc=OSError("read error")))
    assert rc == 1 and hid.created[0].close_calls == 1 and not hid.created[0].is_open
    out = capsys.readouterr().out
    assert "STOPPED" in out and "HID device closed." in out and "stale-input check END: FAILED" in out


def test_main_closes_device_on_ctrl_c_during_stale_check(monkeypatch, tmp_path, capsys):
    rc, hid = run_main(monkeypatch, tmp_path, ScriptedDevice(read_exc=KeyboardInterrupt()))
    assert rc == 130 and hid.created[0].close_calls == 1 and not hid.created[0].is_open
    assert "INTERRUPTED by Ctrl+C" in capsys.readouterr().out


def test_main_closes_device_on_ctrl_c_during_write(monkeypatch, tmp_path):
    class B(ScriptedDevice):
        def write(self, b): raise KeyboardInterrupt()
    rc, hid = run_main(monkeypatch, tmp_path, B())
    assert rc == 130 and hid.created[0].close_calls == 1


def test_main_closes_device_when_endless_reports(monkeypatch, tmp_path):
    rc, hid = run_main(monkeypatch, tmp_path, ScriptedDevice(endless=True))
    assert rc == 1 and hid.created[0].close_calls == 1
    assert list(tmp_path.iterdir()) == []                             # nothing was backed up from a failed check


def test_main_failing_close_does_not_mask_outcome(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(S, "BACKUP_DIR", tmp_path)
    answers = iter(["HUB CLOSED", f"SEND {S.read_state_step().digest}"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    hid = HidWith(ScriptedDevice(read_exc=OSError("read error")))
    orig = hid.device
    def dev():
        d = orig(); d.fail_close = True; return d
    hid.device = dev
    assert S.main(["--live"], hid_module=hid) == 1
    out = capsys.readouterr().out
    assert "STOPPED" in out and "closing the HID device failed" in out


def test_main_opens_only_mi01_and_stage0_allow_list_is_unchanged(monkeypatch, tmp_path):
    rc, hid = run_main(monkeypatch, tmp_path, ScriptedDevice(read_exc=OSError("x")))
    assert hid.created[0].opened_path == MI01["path"]
    assert S.STAGE0_ALLOWED == {0x10, 0x11, 0x14, 0x22} and S.STAGE0_PACKETS == 11
