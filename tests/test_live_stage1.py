"""Stage 1 (first RGB write, key A only) is tested ONLY against a simulated keyboard. No hid module, no hardware."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src import live_stage1 as S
from src import protocol as P
from src.controller import ExperimentAborted, save_backup, write_rgb_step
from src.hid_device import Mi01Transport, TransportError
from src.rgb_buffer import RgbBuffer
from tests.test_controller import FakeDevice
from tests.test_drain_stale import HidWith, ScriptedDevice
from tests.test_hid_lifecycle import MI01

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = bytes([0, 0, 0xFD, 0x78, 3] + list(range(59)))


def make_rgb(a=(0xFF, 0, 0)) -> bytes:
    b = bytearray((i * 7 + 3) % 251 for i in range(384))
    b[135:138] = bytes(a)
    return bytes(b)


class RecordingDevice(FakeDevice):
    """FakeDevice that notes whether a fresh backup already existed when the first AA 23 arrived."""

    def __init__(self, *a, backup_dir=None, apply_writes=True, **kw):
        super().__init__(*a, **kw)
        self.backup_dir, self.apply_writes = backup_dir, apply_writes
        self.backups_at_first_aa23 = None

    def write(self, buf):
        if buf[2] == 0x23 and self.backups_at_first_aa23 is None and self.backup_dir is not None:
            self.backups_at_first_aa23 = sorted(self.backup_dir.glob("rgb_backup_*.json"))
        if buf[2] == 0x23 and not self.apply_writes:
            saved = bytes(self.rgb)
            r = super().write(buf)
            self.rgb[:] = saved                      # device acknowledges but does not change its state
            return r
        return super().write(buf)


REAL = ROOT / "tests" / "fixtures" / "stage0_backup_20261205_090749.json"   # byte-identical copy of the Stage 0 backup


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def baseline(tmp_path, monkeypatch):
    """SYNTHETIC baseline for the flow tests. The production pins (real Stage 0 hash and digests) are monkeypatched to
    this baseline's own values so the flow can be exercised with a fake keyboard; the pins themselves are tested
    separately below WITHOUT any patching."""
    p = save_backup(tmp_path / "baseline", RgbBuffer(make_rgb()), SETTINGS)
    monkeypatch.setattr(S, "APPROVED_BASELINE_SHA256", sha(p))
    monkeypatch.setattr(S, "APPROVED_WRITE_DIGEST", write_rgb_step(RgbBuffer(make_rgb()).with_color(45, S.TARGET_COLOR)).digest)
    return p


def transport(dev):
    t = S.make_transport(hid_module=object())
    t._dev = dev
    return t


def yes(step): return True


def run(tmp_path, baseline, dev=None, confirm=yes, **kw):
    dev = dev or RecordingDevice(make_rgb(), SETTINGS, backup_dir=tmp_path / "bk")
    t = transport(dev)
    st = S.State()
    lines = []
    try:
        S.run_stage1(t, baseline, tmp_path / "bk", confirm, st, out=lines.append)
    finally:
        st.lines = lines
    return dev, t, st


def cmds(dev): return [w[2] for w in dev.written]


# ------------------------------------------------------------------ plan / audits
def test_plan_changes_only_bytes_135_to_137_and_has_no_aa15(baseline):
    base, blob = S.load_baseline(baseline)
    plan = S.build_plan(base, blob)
    pk = plan.write.packets
    assert [p[1] for p in pk] == S.WRITE_SEQUENCE and 0x15 not in [p[1] for p in pk]
    sent = P.rgb_payload(pk[3:10])
    assert [i for i in range(384) if sent[i] != base.data[i]] == [135, 136, 137]
    assert sent[135:138] == bytes([0x00, 0xFF, 0xAA]) and sent[:135] == base.data[:135] and sent[138:] == base.data[138:]
    # only the third AA 23 chunk (offset 112, bytes 112-167) differs from a write of the baseline itself
    same = P.write_rgb_packets(base.data)
    assert [i for i in range(7) if same[i] != pk[3 + i]] == [2]
    assert plan.read.digest == plan.verify.digest and plan.write.digest != plan.read.digest


def test_audits_reject_any_other_change():
    base = RgbBuffer(make_rgb())
    for off in (0, 134, 138, 383):
        bad = bytearray(base.with_color(45, S.TARGET_COLOR).data)
        bad[off] ^= 0x01
        with pytest.raises(S.Stage1Abort):
            S.assert_only_a_changes(base, RgbBuffer(bytes(bad)))
    with pytest.raises(S.Stage1Abort):
        S.assert_only_a_changes(base, base.with_color(45, (1, 2, 3)))         # wrong colour
    with pytest.raises(S.Stage1Abort):
        S.assert_only_a_changes(base, base.with_color(46, S.TARGET_COLOR))    # wrong key (B/neighbour LED)


def test_audit_rejects_tampered_write_packets(baseline):
    base, blob = S.load_baseline(baseline)
    plan = S.build_plan(base, blob)
    bad = list(plan.write.packets)
    p = bytearray(bad[3]); p[8] ^= 1; bad[3] = bytes(p)                       # touch byte 0 in chunk 0
    from dataclasses import replace
    with pytest.raises(S.Stage1Abort):
        S.audit_write_step(replace(plan.write, packets=bad), base, plan.new)
    with pytest.raises(P.ProtocolError):                                       # AA 15 can never be in the group
        S.audit_write_step(replace(plan.write, packets=bad[:3] + P.settings_commit_packets(bytes(64)) + bad[10:]), base, plan.new)


def test_baseline_must_have_a_red(tmp_path, monkeypatch):
    p = save_backup(tmp_path / "b", RgbBuffer(make_rgb((0, 255, 0))), SETTINGS)
    with pytest.raises(S.Stage1Abort, match="SHA-256"):                        # real pin: rejected on the hash first
        S.load_baseline(p)
    assert S.main(["--baseline", str(p)]) == 2
    monkeypatch.setattr(S, "APPROVED_BASELINE_SHA256", sha(p))                 # second layer, hash pin neutralised
    with pytest.raises(S.Stage1Abort, match="expected #FF0000"):
        S.load_baseline(p)


def test_target_is_fixed_to_key_a():
    from src.key_mapping import lookup
    assert S.TARGET_KEY == "A" and lookup("A").offset == S.TARGET_OFFSET == 135
    assert S.TARGET_COLOR == (0x00, 0xFF, 0xAA) and S.EXPECTED_CURRENT == (0xFF, 0, 0)
    with pytest.raises(SystemExit):
        S.main(["--baseline", "x", "--key", "S"])                              # no key/colour option exists
    with pytest.raises(SystemExit):
        S.main(["--baseline", "x", "--color", "FFFFFF"])


# ------------------------------------------------------------------ full flow
def test_full_flow_writes_only_a_and_verifies(tmp_path, baseline):
    dev, t, st = run(tmp_path, baseline)
    assert cmds(dev) == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11] + S.WRITE_SEQUENCE + [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]
    assert len(dev.written) == 33 and 0x15 not in cmds(dev)
    assert all(w[0] == 0 and len(w) == 65 for w in dev.written)
    assert bytes(dev.rgb[135:138]) == bytes([0x00, 0xFF, 0xAA])
    assert bytes(dev.rgb[:135]) == make_rgb()[:135] and bytes(dev.rgb[138:]) == make_rgb()[138:]     # 381 bytes untouched
    assert st.phase == "done" and st.verified is True
    assert [d["outcome"] for d in t.diag] == ["ok"] * 33
    assert any("VERIFIED by read-back" in l for l in st.lines)


def test_fresh_backup_exists_before_the_first_aa23_and_matches(tmp_path, baseline):
    dev, t, st = run(tmp_path, baseline)
    assert dev.backups_at_first_aa23 and len(dev.backups_at_first_aa23) == 1
    d = json.loads(dev.backups_at_first_aa23[0].read_text())
    assert bytes.fromhex(d["rgb_hex"]) == make_rgb() and bytes.fromhex(d["settings_hex"]) == SETTINGS
    assert st.backup == dev.backups_at_first_aa23[0]


def test_every_step_needs_confirmation_in_order(tmp_path, baseline):
    seen = []
    def confirm(step):
        seen.append(step.name.split(":")[0]); return True
    run(tmp_path, baseline, confirm=confirm)
    assert seen == ["STAGE 1.1", "STAGE 1.3", "STAGE 1.4"]


def test_declined_first_step_sends_nothing(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    with pytest.raises(ExperimentAborted):
        run(tmp_path, baseline, dev=dev, confirm=lambda s: False)
    assert dev.written == []


def test_declined_write_step_sends_no_aa23_but_leaves_a_backup(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    with pytest.raises(ExperimentAborted, match="write step not confirmed"):
        run(tmp_path, baseline, dev=dev, confirm=lambda s: s.kind != "write_rgb")
    assert cmds(dev) == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]
    assert bytes(dev.rgb) == make_rgb() and len(list((tmp_path / "bk").glob("rgb_backup_*.json"))) == 1


# ------------------------------------------------------------------ preconditions: nothing is written
@pytest.mark.parametrize("rgb,needle", [
    (make_rgb((0, 255, 0)), "A currently reads #00FF00"),                      # A is not red any more
    (make_rgb((0x00, 0xFF, 0xAA)), "A currently reads #00FFAA"),               # already the target
    (bytes([9]) + make_rgb()[1:], "no longer matches the approved baseline"),   # another key changed
])
def test_precondition_failure_aborts_before_any_write(tmp_path, baseline, rgb, needle):
    dev = RecordingDevice(rgb, SETTINGS)
    with pytest.raises(S.Stage1Abort, match=needle):
        run(tmp_path, baseline, dev=dev)
    assert cmds(dev) == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]               # only the read group was sent
    assert 0x23 not in cmds(dev) and bytes(dev.rgb) == rgb
    assert not (tmp_path / "bk").exists()                                      # no state-changing step -> no backup needed


def test_settings_block_differing_from_baseline_aborts_before_write(tmp_path, baseline):
    other = bytes([0, 0, 0xFD, 0x78, 4] + list(range(59)))
    dev = RecordingDevice(make_rgb(), other)
    with pytest.raises(S.Stage1Abort, match="settings block differs"):
        run(tmp_path, baseline, dev=dev)
    assert 0x23 not in cmds(dev)


def test_settings_change_between_reads_stops_before_any_aa23(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS, fault={"change_settings_after_read": True})
    with pytest.raises(S.Stage1Abort, match="settings block changed"):
        run(tmp_path, baseline, dev=dev)
    assert 0x23 not in cmds(dev) and len(dev.written) == 11 + 3


# ------------------------------------------------------------------ anomalies: stop at once, no retry, no recovery write
@pytest.mark.parametrize("fault,needle,at", [({"drop_after": 16}, "timeout", 17),
                                              ({"short_write_at": 15}, "short", 16),
                                              ({"bad_reply_at": 18}, "unexpected reply", 19)])
def test_anomaly_during_write_group_stops_immediately(tmp_path, baseline, fault, needle, at):
    dev = RecordingDevice(make_rgb(), SETTINGS, fault=fault, backup_dir=tmp_path / "bk")
    t = transport(dev)
    st = S.State()
    with pytest.raises(TransportError, match=needle):
        S.run_stage1(t, baseline, tmp_path / "bk", yes, st, out=lambda *_: None)
    assert len(dev.written) == at                                              # nothing after the failing packet: no retry
    assert 0x15 not in cmds(dev) and st.phase == "writing"
    assert cmds(dev).count(0x23) <= 7 and dev.written.count(dev.written[-1]) >= 1
    assert "PARTIALLY" in S.RECOVERY["writing"].upper() or "partially" in S.RECOVERY["writing"]


def test_acknowledged_but_unapplied_write_fails_verification_without_retry(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS, apply_writes=False)
    with pytest.raises(S.Stage1Abort, match="VERIFICATION FAILED"):
        run(tmp_path, baseline, dev=dev)
    assert cmds(dev).count(0x23) == 7 and len(dev.written) == 33              # exactly one write group, never repeated
    assert bytes(dev.rgb) == make_rgb()


def test_timeout_in_verify_read_is_reported_after_the_write(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS, fault={"drop_after": 23})
    t = transport(dev)
    st = S.State()
    with pytest.raises(TransportError, match="timeout"):
        S.run_stage1(t, baseline, tmp_path / "bk", yes, st, out=lambda *_: None)
    assert st.phase == "verifying" and cmds(dev).count(0x23) == 7 and len(dev.written) == 24


def test_stale_input_aborts_before_anything_is_sent(tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    dev.queue.append(bytes(64))
    with pytest.raises(S.Stage1Abort, match="already pending"):
        run(tmp_path, baseline, dev=dev)
    assert dev.written == []


# ------------------------------------------------------------------ what can be sent
def test_transport_refuses_aa15_and_everything_outside_the_allow_list(tmp_path):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    t = transport(dev)
    for pkt in P.settings_commit_packets(bytes(64)):
        with pytest.raises(P.ProtocolError):
            t.exchange(pkt)
    with pytest.raises(P.ProtocolError):
        t.exchange(bytes([0xAA, 0x3C]) + bytes(62))
    assert dev.written == []
    assert S.STAGE1_ALLOWED == {0x10, 0x11, 0x14, 0x22, 0x23} and S.STAGE1_PACKETS == 33
    assert not hasattr(S, "commit_step") and not hasattr(S, "settings_commit_packets")


def test_packet_cap_is_33_and_no_extra_command_after_a_full_run(tmp_path, baseline):
    dev, t, _ = run(tmp_path, baseline)
    with pytest.raises(TransportError, match="cap"):
        t.exchange(P.control_packet(P.CMD_BEGIN))
    assert len(dev.written) == 33


def test_source_has_no_retry_construct():
    src = (ROOT / "src" / "live_stage1.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "while " not in code and "retry(" not in code.lower() and "time.sleep" not in code
    assert code.count("transport.exchange(") == 2                              # _run_group + the write loop, nothing else


# ------------------------------------------------------------------ CLI
def test_dry_mode_prints_digests_packets_and_imports_no_hid():
    code = ("import sys; sys.path.insert(0,'.'); import src.live_stage1 as s;"
            f"rc = s.main(['--baseline', r'{REAL}']); assert rc == 0 and 'hid' not in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
    assert "DRY RUN" in r.stdout and "Digests: READ 744db02f   WRITE 7deefd99   VERIFY 744db02f" in r.stdout
    assert r.stdout.count(" OUT AA 23") == 7
    assert "#FF0000 -> #00FFAA" in r.stdout and "AA 15 and everything else are refused" in r.stdout


def run_main(monkeypatch, behaviour, baseline, tmp_path, answers=None):
    monkeypatch.setattr(S, "BACKUP_DIR", tmp_path / "live_bk")
    base, blob = S.load_baseline(baseline)
    plan = S.build_plan(base, blob)
    seq = answers or ["HUB CLOSED", f"SEND {plan.read.digest}", f"SEND {plan.write.digest}", f"SEND {plan.verify.digest}"]
    it = iter(seq)
    monkeypatch.setattr("builtins.input", lambda *_: next(it))
    hid = HidWith(behaviour)
    return S.main(["--baseline", str(baseline), "--live"], hid_module=hid), hid


class DeviceAsBehaviour:
    def __init__(self, dev): self.dev = dev
    def read(self, n, timeout_ms=0): return self.dev.read(n, timeout_ms)
    def write(self, b): return self.dev.write(b)


def test_live_main_happy_path_with_fake_closes_device(monkeypatch, tmp_path, baseline, capsys):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    rc, hid = run_main(monkeypatch, DeviceAsBehaviour(dev), baseline, tmp_path)
    out = capsys.readouterr().out
    assert rc == 0 and hid.created[0].close_calls == 1 and hid.created[0].opened_path == MI01["path"]
    assert bytes(dev.rgb[135:138]) == bytes([0, 0xFF, 0xAA]) and "VERIFIED by read-back" in out and "NOT a physical" in out


def test_live_main_wrong_write_digest_sends_no_write(monkeypatch, tmp_path, baseline):
    dev = RecordingDevice(make_rgb(), SETTINGS)
    base, blob = S.load_baseline(baseline)
    plan = S.build_plan(base, blob)
    rc, hid = run_main(monkeypatch, DeviceAsBehaviour(dev), baseline, tmp_path,
                       ["HUB CLOSED", f"SEND {plan.read.digest}", "SEND 00000000"])
    assert rc == 1 and 0x23 not in cmds(dev) and hid.created[0].close_calls == 1


def test_live_main_ctrl_c_during_write_closes_device_and_warns_partial(monkeypatch, tmp_path, baseline, capsys):
    class B(DeviceAsBehaviour):
        n = 0
        def write(self, b):
            B.n += 1
            if B.n == 16: raise KeyboardInterrupt()                            # during the AA 23 chunks
            return self.dev.write(b)
    dev = RecordingDevice(make_rgb(), SETTINGS)
    rc, hid = run_main(monkeypatch, B(dev), baseline, tmp_path)
    out = capsys.readouterr().out
    assert rc == 130 and hid.created[0].close_calls == 1
    assert "phase 'writing'" in out and "partially written" in out and "NOTHING further was sent" in out


def test_live_main_without_hub_closed_never_opens(monkeypatch, tmp_path, baseline):
    opened = []
    monkeypatch.setattr(Mi01Transport, "open", lambda self: opened.append(1))
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    assert S.main(["--baseline", str(baseline), "--live"]) == 1 and opened == []


# ------------------------------------------------------------------ pins: exact baseline hash and fixed digests (NO patching)
def tamper(tmp_path, *, rgb_byte=None, settings_byte=None, reformat=False, name="tampered.json") -> Path:
    d = json.loads(REAL.read_text(encoding="utf-8"))
    rgb, st = bytearray.fromhex(d["rgb_hex"]), bytearray.fromhex(d["settings_hex"])
    if rgb_byte is not None:
        rgb[rgb_byte] ^= 0x01
    if settings_byte is not None:
        st[settings_byte] ^= 0x01
    d["rgb_hex"], d["settings_hex"] = rgb.hex(), st.hex()
    p = tmp_path / name
    p.write_text(json.dumps(d, indent=4 if reformat else 2), encoding="utf-8")
    return p


def test_pins_are_the_documented_constants_and_the_fixture_is_the_stage0_backup():
    assert S.APPROVED_BASELINE_SHA256 == "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"
    assert (S.APPROVED_READ_DIGEST, S.APPROVED_WRITE_DIGEST, S.APPROVED_VERIFY_DIGEST) == ("744db02f", "7deefd99", "744db02f")
    assert sha(REAL) == S.APPROVED_BASELINE_SHA256
    real = ROOT / "backups" / "rgb_backup_20261205_090749.json"
    if real.exists():
        assert sha(real) == S.APPROVED_BASELINE_SHA256                         # the original on disk is untouched


def test_exact_stage0_backup_produces_the_approved_digests():
    base, blob = S.load_baseline(REAL)
    plan = S.build_plan(base, blob)
    assert (plan.read.digest, plan.write.digest, plan.verify.digest) == ("744db02f", "7deefd99", "744db02f")
    assert tuple(base.data[135:138]) == (0xFF, 0, 0)


@pytest.mark.parametrize("byte", [0, 1, 2, 134, 138, 383])
def test_baseline_with_A_still_red_but_any_other_byte_changed_is_rejected(tmp_path, byte):
    p = tamper(tmp_path, rgb_byte=byte)
    assert tuple(bytes.fromhex(json.loads(p.read_text())["rgb_hex"])[135:138]) == (0xFF, 0, 0)    # A untouched
    with pytest.raises(S.Stage1Abort, match="SHA-256"):
        S.load_baseline(p)


def test_baseline_with_altered_settings_is_rejected(tmp_path):
    for i in (0, 1, 63):
        with pytest.raises(S.Stage1Abort, match="SHA-256"):
            S.load_baseline(tamper(tmp_path, settings_byte=i, name=f"s{i}.json"))


def test_baseline_with_identical_values_but_different_file_text_is_rejected(tmp_path):
    p = tamper(tmp_path, reformat=True)                                         # same data, different JSON formatting
    with pytest.raises(S.Stage1Abort, match="SHA-256"):
        S.load_baseline(p)


def test_wrong_hash_is_rejected_before_the_hid_device_is_opened(tmp_path, monkeypatch):
    bad = tamper(tmp_path, rgb_byte=0)
    hid = HidWith(ScriptedDevice())
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked for confirmation although the baseline is wrong"))
    assert S.main(["--baseline", str(bad), "--live"], hid_module=hid) == 2
    assert hid.enumerate_calls == [] and hid.created == []                      # not even enumerated


def test_second_layer_changed_byte_with_hash_pin_neutralised_is_caught_by_the_digest_pin(tmp_path, monkeypatch):
    bad = tamper(tmp_path, rgb_byte=0)
    monkeypatch.setattr(S, "APPROVED_BASELINE_SHA256", sha(bad))               # pretend the hash check passed
    base, blob = S.load_baseline(bad)
    with pytest.raises(S.Stage1Abort, match="planned WRITE digest [0-9a-f]+ != approved 7deefd99"):
        S.build_plan(base, blob)
    hid = HidWith(ScriptedDevice())
    assert S.main(["--baseline", str(bad), "--live"], hid_module=hid) == 2
    assert hid.enumerate_calls == [] and hid.created == []


def test_second_layer_altered_settings_is_caught_by_the_fresh_settings_gate(tmp_path, monkeypatch):
    bad = tamper(tmp_path, settings_byte=1)
    monkeypatch.setattr(S, "APPROVED_BASELINE_SHA256", sha(bad))
    d = json.loads(REAL.read_text())
    dev = RecordingDevice(bytes.fromhex(d["rgb_hex"]), bytes.fromhex(d["settings_hex"]))    # keyboard still has the true settings
    t = transport(dev)
    with pytest.raises(S.Stage1Abort, match="settings block differs"):
        S.run_stage1(t, bad, tmp_path / "bk", yes, S.State(), out=lambda *_: None)
    assert 0x23 not in cmds(dev)


def test_digest_constants_are_enforced_during_plan_construction_before_any_device(monkeypatch):
    base, blob = S.load_baseline(REAL)
    for const, name in (("APPROVED_WRITE_DIGEST", "WRITE"), ("APPROVED_READ_DIGEST", "READ"), ("APPROVED_VERIFY_DIGEST", "VERIFY")):
        with monkeypatch.context() as m:
            m.setattr(S, const, "deadbeef")
            with pytest.raises(S.Stage1Abort, match=f"planned {name} digest"):
                S.build_plan(base, blob)
    hid = HidWith(ScriptedDevice())
    monkeypatch.setattr(S, "APPROVED_WRITE_DIGEST", "deadbeef")
    assert S.main(["--baseline", str(REAL), "--live"], hid_module=hid) == 2
    assert hid.enumerate_calls == [] and hid.created == []


def test_run_stage1_checks_the_fixed_constant_not_the_plan_digest():
    src = (ROOT / "src" / "live_stage1.py").read_text(encoding="utf-8")
    assert "write.digest != APPROVED_WRITE_DIGEST" in src and "write.digest != plan.write.digest" not in src


def test_full_flow_against_the_real_baseline_and_real_pins(tmp_path):
    d = json.loads(REAL.read_text())
    dev = RecordingDevice(bytes.fromhex(d["rgb_hex"]), bytes.fromhex(d["settings_hex"]))
    t = transport(dev)
    st = S.run_stage1(t, REAL, tmp_path / "bk", yes, S.State(), out=lambda *_: None)
    assert st.phase == "done" and st.verified and len(dev.written) == 33
    assert bytes(dev.rgb[135:138]) == bytes([0, 0xFF, 0xAA]) and sha(REAL) == S.APPROVED_BASELINE_SHA256
