import struct
import subprocess
import sys
from pathlib import Path

import pytest

from src import controller as C
from src import protocol as P
from src.hid_device import Mi01Transport, TransportError, select_device
from src.key_mapping import lookup
from src.rgb_buffer import RgbBuffer

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- simulated keyboard (no hardware, no hid)
class FakeDevice:
    """Behaves like the captured keyboard: lock-step replies, state buffer, echo for writes."""

    def __init__(self, rgb: bytes, settings: bytes, fault=None):
        self.rgb, self.settings = bytearray(rgb), bytearray(settings)
        self.written: list[bytes] = []          # exactly what was handed to write(), incl. report-ID byte
        self.queue: list[bytes] = []
        self.fault = fault or {}                 # {"drop_after": n, "bad_reply_at": n, "short_write_at": n, "change_settings_after_read": True}
        self.reads_of_settings = 0

    def set_nonblocking(self, v): pass
    def close(self): pass

    def write(self, buf):
        n = len(self.written)
        self.written.append(bytes(buf))
        if self.fault.get("short_write_at") == n:
            return -1
        pkt = bytes(buf[1:])
        cmd = pkt[1]
        off, ln = struct.unpack_from("<HH", pkt, 2)
        rep = bytearray(pkt)
        rep[7] = 0x55
        if cmd == 0x22:
            rep[8:8 + ln] = self.rgb[off:off + ln]
        elif cmd == 0x14:
            if off == 0:
                self.reads_of_settings += 1
            rep[8:8 + ln] = self.settings[off:off + ln]
            if self.fault.get("change_settings_after_read") and self.reads_of_settings >= 2:
                rep[10] ^= 0xFF
        elif cmd == 0x23:
            self.rgb[off:off + ln] = pkt[8:8 + ln]
        if self.fault.get("bad_reply_at") == n:
            rep[7] = 0x00
        if self.fault.get("drop_after") is not None and n >= self.fault["drop_after"]:
            return len(buf)                       # no reply: timeout
        self.queue.append(bytes(rep))
        return len(buf)

    def read(self, n, timeout_ms=0):
        # Faithful to cython-hidapi 0.15.0: timeout_ms <= 0 -> hid_read() -> blocks FOREVER in blocking mode when no
        # report is pending (this hung the first Stage 0 attempt). Tests must never reach that call.
        if self.queue:
            return list(self.queue.pop(0))
        if timeout_ms > 0:
            return []
        raise AssertionError("read(timeout_ms<=0) on an empty queue would block forever in cython-hidapi 0.15.0")


def make(fault=None, rgb=None, allowed=P.ALLOWED_DEFAULT):
    rgb = rgb if rgb is not None else bytes([(i * 7) % 251 for i in range(384)])
    settings = bytes([0, 0, 0xFD, 0x78, 3] + [i for i in range(59)])
    dev = FakeDevice(rgb, settings, fault)
    t = Mi01Transport(hid_module=object(), allowed=allowed)
    t._dev = dev
    return t, dev, rgb


def yes(step): return True
def no(step): return False


# ---------------------------------------------------------------- full flow
def test_full_update_changes_only_esc_and_backs_up(tmp_path):
    t, dev, rgb = make()
    res = C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert res.steps_done == ["READ current state", "WRITE RGB buffer"]
    assert bytes(dev.rgb[:3]) == bytes([0, 255, 0])
    assert bytes(dev.rgb[3:]) == rgb[3:]                         # 127 other LEDs untouched
    assert res.base.data == rgb and res.backup_path.exists()
    assert all(w[0] == 0x00 and len(w) == 65 for w in dev.written)   # report-ID byte + 64
    cmds = [w[2] for w in dev.written]
    assert cmds == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11] + [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]
    assert 0x15 not in cmds


def test_commit_requires_explicit_transport_permission(tmp_path):
    t, dev, _ = make()                                          # default transport: AA 15 not allowed
    with pytest.raises(C.ExperimentAborted, match="AA 15"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path, include_commit=True)
    assert dev.written == []                                    # refused before anything was sent


def test_commit_and_verify_are_opt_in(tmp_path):
    t, dev, _ = make(allowed=P.ALLOWED_WITH_COMMIT)
    res = C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path, include_commit=True, verify=True)
    assert res.verified is True and res.steps_done[-2:] == ["COMMIT", "VERIFY"]
    cmds = [w[2] for w in dev.written]
    assert cmds.count(0x15) == 3
    # AA 15 sequence: flagged, tail, restored
    a15 = [w[1:] for w in dev.written if w[2] == 0x15]
    assert a15[0][9] == 1 and a15[2][9] == 0


def test_every_step_needs_confirmation_and_decline_sends_nothing(tmp_path):
    t, dev, _ = make()
    with pytest.raises(C.ExperimentAborted):
        C.run_single_key_update(t, "Esc", (0, 255, 0), no, tmp_path)
    assert dev.written == []
    seen = []
    t, dev, _ = make()
    C.run_single_key_update(t, "Esc", (0, 255, 0), lambda s: seen.append(s.name) or True, tmp_path)
    assert seen == ["READ current state", "WRITE RGB buffer"]


def test_decline_second_step_leaves_device_state_unchanged(tmp_path):
    t, dev, rgb = make()
    calls = iter([True, False])
    with pytest.raises(C.ExperimentAborted):
        C.run_single_key_update(t, "Esc", (0, 255, 0), lambda s: next(calls), tmp_path)
    assert bytes(dev.rgb) == rgb and all(w[2] != 0x23 for w in dev.written)


def test_only_physically_confirmed_keys_can_be_targeted(tmp_path):
    t, dev, _ = make()
    for k in ("Q", "R", "Enter", "NoSuchKey"):         # S was promoted on 2026-12-05 (user decision); R is still capture-only
        with pytest.raises(P.ProtocolError):
            C.run_single_key_update(t, k, (0, 255, 0), yes, tmp_path)
    assert dev.written == []
    assert lookup("esc").offset == 0 and lookup("Esc").led == 0
    # A was promoted on 2026-12-05 (user decision F1); its evidence source must stay recorded
    a = lookup("A")
    assert a.offset == 135 and a.led == 45 and a.physically_confirmed
    assert "onboard" in a.evidence and "read-back" in a.evidence and "Stage 1" in a.evidence and "USER-REPORTED" in a.evidence


def test_no_change_needed_stops_before_writing(tmp_path):
    rgb = bytes([0, 255, 0]) + bytes(381)
    t, dev, _ = make(rgb=rgb)
    with pytest.raises(P.ProtocolError):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert all(w[2] != 0x23 for w in dev.written)


# ---------------------------------------------------------------- stop on anything unexpected
def test_timeout_stops_immediately(tmp_path):
    t, dev, _ = make({"drop_after": 5})
    t.timeout_ms = 1
    with pytest.raises(TransportError, match="timeout"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert len(dev.written) == 6                               # packet 5 (0-based) was the last one sent


def test_bad_reply_stops_immediately(tmp_path):
    t, dev, _ = make({"bad_reply_at": 12})                     # inside the write group
    with pytest.raises(TransportError, match="unexpected reply"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert len(dev.written) == 13


def test_short_write_stops(tmp_path):
    t, dev, _ = make({"short_write_at": 3})
    with pytest.raises(TransportError, match="short"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert len(dev.written) == 4


def test_settings_changing_between_reads_stops_before_any_rgb_chunk(tmp_path):
    t, dev, _ = make({"change_settings_after_read": True})
    # first read-group returns the changed byte too, so make the first group clean: flip only from the 3rd settings read on
    dev.fault["change_settings_after_read"] = False
    orig = dev.write

    def write(buf):
        if sum(1 for w in dev.written if w[2] == 0x14 and w[3] == 0) >= 1 and len([w for w in dev.written if w[2] == 0x23]) == 0 \
                and len([w for w in dev.written if w[2] == 0x11]) >= 1:
            dev.fault["change_settings_after_read"] = True
            dev.reads_of_settings = 2
        return orig(buf)
    dev.write = write
    with pytest.raises(C.ExperimentAborted, match="settings block changed"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert all(w[2] != 0x23 for w in dev.written)


def test_stale_input_reports_abort_before_sending(tmp_path):
    t, dev, _ = make()
    dev.queue.append(b"\xaa" + bytes(63))
    with pytest.raises(C.ExperimentAborted, match="already pending"):
        C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert dev.written == []


def test_packet_cap_and_revalidation():
    t, dev, _ = make()
    t.max_packets = 2
    t.exchange(P.control_packet(0x10))
    t.exchange(P.control_packet(0x10))
    with pytest.raises(TransportError, match="cap"):
        t.exchange(P.control_packet(0x10))
    t2, dev2, _ = make()
    with pytest.raises(P.ProtocolError):                        # transport itself re-validates
        t2.exchange(bytes([0xAA, 0x30]) + bytes(62))
    with pytest.raises(P.ProtocolError):
        t2.exchange(P.settings_commit_packets(bytes(64))[0])    # AA 15 not allowed on a default transport
    assert dev2.written == []


def test_unopened_transport_refuses():
    with pytest.raises(TransportError):
        Mi01Transport(hid_module=object()).exchange(P.control_packet(0x10))


# ---------------------------------------------------------------- device selection
def dev(path, iface, page, usage):
    return dict(vendor_id=0x36B0, product_id=0x3021, interface_number=iface, usage_page=page, usage=usage, path=path)


MI01 = rb"\\?\HID#VID_36B0&PID_3021&MI_01#8&1ab65436&0&0000#{x}"
COL05 = rb"\\?\HID#VID_36B0&PID_3021&MI_02&Col05#8&78637f8&0&0004#{x}"


def test_select_device_picks_only_mi01():
    all7 = [dev(b"kbd", 0, 1, 6), dev(MI01, 1, 0xFF60, 0x61), dev(COL05, 2, 0xFF00, 1)]
    assert select_device(all7)["path"] == MI01


def test_select_device_never_returns_col05_or_ambiguous():
    with pytest.raises(TransportError):
        select_device([dev(COL05, 2, 0xFF00, 1)])
    with pytest.raises(TransportError):
        select_device([dev(MI01, 1, 0xFF60, 0x61), dev(MI01 + b"2", 1, 0xFF60, 0x61)])
    with pytest.raises(TransportError):
        select_device([dev(COL05, 1, 0xFF60, 0x61)])           # right usage but a Col05 path: refused
    with pytest.raises(TransportError):
        select_device([])


# ---------------------------------------------------------------- restore
def test_restore_writes_backup_back(tmp_path):
    t, dev, rgb = make()
    res = C.run_single_key_update(t, "Esc", (0, 255, 0), yes, tmp_path)
    assert bytes(dev.rgb[:3]) == bytes([0, 255, 0])
    t2 = Mi01Transport(hid_module=object())
    t2._dev = dev
    C.run_restore(t2, res.backup_path, yes)
    assert bytes(dev.rgb) == rgb


# ---------------------------------------------------------------- dry-run isolation
def test_dry_run_plan_has_exact_expected_sequence():
    base = RgbBuffer(bytes(384))
    steps = C.plan_dry_run(base, "Esc", (0, 255, 0))
    assert [s.kind for s in steps] == ["read_state", "write_rgb"]
    assert [p[1] for p in steps[0].packets] == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]
    assert [p[1] for p in steps[1].packets] == [0x10, 0x14, 0x14] + [0x23] * 7 + [0x11]
    assert steps[1].packets[3][8:11] == bytes([0, 255, 0])
    assert "AA 23" in C.render_plan(steps)


def test_dry_run_and_controller_never_import_hid():
    code = ("import sys; sys.path.insert(0,'.'); import src.dry_run, src.controller, src.protocol, src.rgb_buffer, src.key_mapping;"
            "assert 'hid' not in sys.modules, 'hid was imported'; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr


def test_dry_run_cli_prints_and_exits_zero():
    r = subprocess.run([sys.executable, "-I", str(ROOT / "src" / "dry_run.py"), "--key", "Esc", "--color", "00FF00"],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "DRY RUN: nothing is sent" in r.stdout and r.stdout.count(" OUT AA 23") == 7


def test_cli_has_no_live_option():
    src = (ROOT / "src" / "dry_run.py").read_text(encoding="utf-8")
    assert "--live" not in src and "import hid" not in src and "Mi01Transport" not in src


def test_s_evidence_records_stage2_and_s_is_promoted_by_user_decision():
    s = lookup("S", require_confirmed=False)
    assert s.offset == 138 and s.physically_confirmed is True and lookup("S").offset == 138
    assert "Stage 2" in s.evidence and "USER-REPORTED" in s.evidence and "S_BLUE.pcapng" in s.evidence
