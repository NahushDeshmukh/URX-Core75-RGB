"""Stage 2 (two keys in one AA 23 transaction: A preserved, S -> yellow) is tested ONLY against a simulated keyboard.
No hid module, no hardware. The real pins are used throughout (nothing is monkeypatched except where a test says so)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src import live_stage1 as S1
from src import live_stage2 as S
from src import protocol as P
from src.controller import ExperimentAborted
from src.hid_device import Mi01Transport, TransportError
from src.key_mapping import KEYS, lookup
from src.rgb_buffer import RgbBuffer
from tests.test_drain_stale import HidWith, ScriptedDevice
from tests.test_hid_lifecycle import MI01
from tests.test_live_stage1 import REAL, DeviceAsBehaviour, RecordingDevice, sha, tamper

ROOT = Path(__file__).resolve().parent.parent
STAGE0, SETTINGS = S.load_stage0_baseline(REAL)
EXPECTED = S.derive_expected(STAGE0)                      # Stage 0 buffer with A = 00FFAA (what Stage 1 should have left)
EXP = EXPECTED.data
YELLOW = bytes([0xFF, 0xFF, 0x00])


def with_bytes(buf: bytes, off: int, val: bytes) -> bytes:
    b = bytearray(buf)
    b[off:off + len(val)] = val
    return bytes(b)


def transport(dev):
    t = S.make_transport(hid_module=object())
    t._dev = dev
    return t


def yes(step): return True


def device(rgb=EXP, settings=SETTINGS, **kw):
    return RecordingDevice(rgb, settings, **kw)


def run(tmp_path, dev=None, confirm=yes):
    dev = dev or device(backup_dir=tmp_path / "bk")
    t = transport(dev)
    st = S.State()
    S.run_stage2(t, REAL, tmp_path / "bk", confirm, st, out=lambda *_: None)
    return dev, t, st


def cmds(dev): return [w[2] for w in dev.written]


READ_GROUP = [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]


# ------------------------------------------------------------------ pins and plan
def test_pins_and_fixture():
    assert S.APPROVED_STAGE0_BASELINE_SHA256 == S1.APPROVED_BASELINE_SHA256 == sha(REAL)
    assert S.APPROVED_EXPECTED_BUFFER_SHA256 == "4670469c10e2a170ebf2059fee6c7619560d3d4850e21438ecca1d100c204cf3"
    assert (S.APPROVED_READ_DIGEST, S.APPROVED_WRITE_DIGEST, S.APPROVED_VERIFY_DIGEST) == ("744db02f", "f7bd2ace", "744db02f")
    assert S1.APPROVED_WRITE_DIGEST == "7deefd99"                          # Stage 1 constants untouched
    assert S.TARGET_COLOR == (0xFF, 0xFF, 0x00) and S.EXPECTED_CURRENT == (0, 0, 0xFF) and S.KEEP_COLOR == (0, 0xFF, 0xAA)
    assert (S.TARGET_KEY, S.TARGET_OFFSET, S.KEEP_KEY, S.KEEP_OFFSET) == ("S", 138, "A", 135)


def test_exact_plan_and_digests():
    plan = S.build_plan(STAGE0, SETTINGS)
    assert (plan.read.digest, plan.write.digest, plan.verify.digest) == ("744db02f", "f7bd2ace", "744db02f")
    pk = plan.write.packets
    assert [p[1] for p in pk] == S.WRITE_SEQUENCE and 0x15 not in [p[1] for p in pk]
    assert tuple(EXP[135:138]) == (0, 0xFF, 0xAA) and tuple(EXP[138:141]) == (0, 0, 0xFF)      # expected pre-write state


def test_buffer_diff_is_exactly_the_three_bytes_of_s_and_a_is_untouched():
    plan = S.build_plan(STAGE0, SETTINGS)
    sent = P.rgb_payload(plan.write.packets[3:10])
    assert [i for i in range(384) if sent[i] != EXP[i]] == [138, 139, 140]
    assert sent[138:141] == YELLOW and sent[135:138] == bytes([0, 0xFF, 0xAA])        # A carried unchanged
    assert sent[:138] == EXP[:138] and sent[141:] == EXP[141:]                         # 381 bytes identical
    same = P.write_rgb_packets(EXP)
    assert [i for i in range(7) if same[i] != plan.write.packets[3 + i]] == [2]        # only chunk 3 (offset 112) differs
    # relative to the Stage 0 baseline (A still red there) six bytes would differ: A (3, from Stage 1) and S (3)
    assert [i for i in range(384) if sent[i] != STAGE0.data[i]] == [135, 136, 137, 138, 139, 140]


def test_audit_helpers_reject_anything_but_s():
    base = EXPECTED
    good = base.with_color(46, S.TARGET_COLOR)
    S.assert_only_s_changes(base, good)
    for off in (0, 134, 141, 383):                                                     # any other byte
        bad = bytearray(good.data); bad[off] ^= 1
        with pytest.raises(S.Stage2Abort):
            S.assert_only_s_changes(base, RgbBuffer(bytes(bad)))
    for off in (135, 136, 137):                                                        # A's bytes
        bad = bytearray(good.data); bad[off] ^= 1
        with pytest.raises(S.Stage2Abort):
            S.assert_only_s_changes(base, RgbBuffer(bytes(bad)))
    with pytest.raises(S.Stage2Abort):
        S.assert_only_s_changes(base, base.with_color(46, (1, 2, 3)))                  # wrong colour
    with pytest.raises(S.Stage2Abort):
        S.assert_only_s_changes(base, base.with_color(47, S.TARGET_COLOR))             # neighbour key (D, offset 141)
    with pytest.raises(S.Stage2Abort):
        S.assert_only_s_changes(STAGE0, STAGE0.with_color(46, S.TARGET_COLOR))         # A red in the base: not the expected state


def test_audit_rejects_tampered_write_packets():
    from dataclasses import replace
    plan = S.build_plan(STAGE0, SETTINGS)
    bad = list(plan.write.packets)
    p = bytearray(bad[3]); p[8] ^= 1; bad[3] = bytes(p)
    with pytest.raises(S.Stage2Abort):
        S.audit_write_step(replace(plan.write, packets=bad), EXPECTED, plan.new)
    with pytest.raises(P.ProtocolError):
        S.audit_write_step(replace(plan.write, packets=bad[:3] + P.settings_commit_packets(bytes(64)) + bad[10:]), EXPECTED, plan.new)


def test_key_policy_s_was_promoted_after_stage2_by_user_decision_and_stage2_still_resolves():
    # 2026-12-05: the user promoted S to physically_confirmed (user-reported). Other capture-only keys are still refused.
    assert KEYS["S"].physically_confirmed is True and KEYS["A"].physically_confirmed is True
    assert lookup("S").offset == 138
    with pytest.raises(P.ProtocolError):
        lookup("R")                                                                    # the project rule still refuses unconfirmed keys
    S.resolve_keys()                                                                   # Stage 2 script is unchanged and still resolves
    assert lookup("S", require_confirmed=False).offset == 138 and lookup("A").offset == 135


def test_baseline_tampering_is_rejected_before_any_device(tmp_path, monkeypatch):
    for kw in ({"rgb_byte": 0}, {"rgb_byte": 138}, {"settings_byte": 1}, {"reformat": True}):
        with pytest.raises(S.Stage2Abort, match="SHA-256"):
            S.load_stage0_baseline(tamper(tmp_path, name="t.json", **kw))
    hid = HidWith(ScriptedDevice())
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("prompted although the baseline is wrong"))
    assert S.main(["--baseline", str(tamper(tmp_path, rgb_byte=0)), "--live"], hid_module=hid) == 2
    assert hid.enumerate_calls == [] and hid.created == []


def test_digest_and_expected_buffer_constants_are_enforced_before_any_device(monkeypatch):
    for const in ("APPROVED_WRITE_DIGEST", "APPROVED_READ_DIGEST", "APPROVED_VERIFY_DIGEST"):
        with monkeypatch.context() as m:
            m.setattr(S, const, "deadbeef")
            with pytest.raises(S.Stage2Abort, match="planned .* digest"):
                S.build_plan(STAGE0, SETTINGS)
    with monkeypatch.context() as m:
        m.setattr(S, "APPROVED_EXPECTED_BUFFER_SHA256", "0" * 64)
        with pytest.raises(S.Stage2Abort, match="expected pre-write buffer"):
            S.build_plan(STAGE0, SETTINGS)
    hid = HidWith(ScriptedDevice())
    monkeypatch.setattr(S, "APPROVED_WRITE_DIGEST", "deadbeef")
    assert S.main(["--baseline", str(REAL), "--live"], hid_module=hid) == 2
    assert hid.enumerate_calls == [] and hid.created == []
    src = (ROOT / "src" / "live_stage2.py").read_text(encoding="utf-8")
    assert "write.digest != APPROVED_WRITE_DIGEST" in src and "write.digest != plan.write.digest" not in src


# ------------------------------------------------------------------ full flow
def test_full_flow_changes_only_s_and_verifies_both_keys(tmp_path):
    dev, t, st = run(tmp_path)
    assert cmds(dev) == READ_GROUP + S.WRITE_SEQUENCE + READ_GROUP and len(dev.written) == 33
    assert 0x15 not in cmds(dev) and all(w[0] == 0 and len(w) == 65 for w in dev.written)
    assert bytes(dev.rgb[138:141]) == YELLOW and bytes(dev.rgb[135:138]) == bytes([0, 0xFF, 0xAA])
    assert bytes(dev.rgb[:138]) == EXP[:138] and bytes(dev.rgb[141:]) == EXP[141:]
    assert st.phase == "done" and st.verified is True and [d["outcome"] for d in t.diag] == ["ok"] * 33


def test_fresh_backup_exists_before_first_aa23_and_equals_the_read_state(tmp_path):
    dev, t, st = run(tmp_path)
    assert dev.backups_at_first_aa23 and len(dev.backups_at_first_aa23) == 1
    d = json.loads(dev.backups_at_first_aa23[0].read_text())
    assert bytes.fromhex(d["rgb_hex"]) == EXP and bytes.fromhex(d["settings_hex"]) == SETTINGS


def test_every_step_needs_its_own_confirmation_in_order(tmp_path):
    seen = []
    run(tmp_path, confirm=lambda s: seen.append(s.name.split(":")[0]) or True)
    assert seen == ["STAGE 2.1", "STAGE 2.3", "STAGE 2.4"]


def test_declined_first_and_write_steps(tmp_path):
    d1 = device()
    with pytest.raises(ExperimentAborted):
        run(tmp_path, dev=d1, confirm=lambda s: False)
    assert d1.written == []
    d2 = device()
    with pytest.raises(ExperimentAborted, match="write step not confirmed"):
        run(tmp_path, dev=d2, confirm=lambda s: s.kind != "write_rgb")
    assert cmds(d2) == READ_GROUP and bytes(d2.rgb) == EXP


# ------------------------------------------------------------------ preconditions: nothing is written
@pytest.mark.parametrize("rgb,needle", [
    (with_bytes(EXP, 135, bytes([0xFF, 0, 0])), "A currently reads #FF0000"),              # Stage 1 never applied
    (with_bytes(EXP, 135, bytes([0, 0xFF, 0x00])), "A currently reads #00FF00"),           # A changed
    (with_bytes(EXP, 138, YELLOW), "S currently reads #FFFF00"),                           # S already yellow
    (with_bytes(EXP, 138, bytes([0, 0xFF, 0])), "S currently reads #00FF00"),              # S not blue
    (with_bytes(EXP, 0, bytes([9])), "does not match the approved expected buffer"),       # another key changed
    (with_bytes(EXP, 383, bytes([1])), "does not match the approved expected buffer"),
])
def test_precondition_failure_aborts_before_any_write(tmp_path, rgb, needle):
    dev = device(rgb)
    with pytest.raises(S.Stage2Abort, match=needle):
        run(tmp_path, dev=dev)
    assert cmds(dev) == READ_GROUP and 0x23 not in cmds(dev) and bytes(dev.rgb) == rgb
    assert not (tmp_path / "bk").exists()


def test_settings_differing_from_stage0_aborts(tmp_path):
    other = bytearray(SETTINGS); other[1] ^= 1
    dev = device(settings=bytes(other))
    with pytest.raises(S.Stage2Abort, match="settings block differs"):
        run(tmp_path, dev=dev)
    assert 0x23 not in cmds(dev)


def test_settings_change_between_reads_stops_before_any_aa23(tmp_path):
    dev = device(fault={"change_settings_after_read": True})
    with pytest.raises(S.Stage2Abort, match="settings block changed"):
        run(tmp_path, dev=dev)
    assert 0x23 not in cmds(dev) and len(dev.written) == 14


def test_stale_input_aborts_before_anything_is_sent(tmp_path):
    dev = device()
    dev.queue.append(bytes(64))
    with pytest.raises(S.Stage2Abort, match="already pending"):
        run(tmp_path, dev=dev)
    assert dev.written == []


# ------------------------------------------------------------------ anomalies and verification failures: stop, no retry
@pytest.mark.parametrize("fault,needle,at", [({"drop_after": 16}, "timeout", 17), ({"short_write_at": 15}, "short", 16),
                                              ({"bad_reply_at": 18}, "unexpected reply", 19)])
def test_anomaly_during_write_stops_immediately(tmp_path, fault, needle, at):
    dev = device(fault=fault)
    t = transport(dev)
    st = S.State()
    with pytest.raises(TransportError, match=needle):
        S.run_stage2(t, REAL, tmp_path / "bk", yes, st, out=lambda *_: None)
    assert len(dev.written) == at and 0x15 not in cmds(dev) and st.phase == "writing"
    assert "partially written" in S.RECOVERY["writing"]


def test_unapplied_write_fails_verification_without_retry(tmp_path):
    dev = device(apply_writes=False)
    with pytest.raises(S.Stage2Abort, match="VERIFICATION FAILED"):
        run(tmp_path, dev=dev)
    assert cmds(dev).count(0x23) == 7 and len(dev.written) == 33 and bytes(dev.rgb) == EXP


def test_verification_catches_collateral_change_to_a(tmp_path):
    class CorruptsA(RecordingDevice):
        def write(self, buf):
            r = super().write(buf)
            if buf[2] == 0x23:
                self.rgb[135:138] = bytes([0xFF, 0, 0])                                 # device 'forgets' A
            return r
    with pytest.raises(S.Stage2Abort, match="VERIFICATION FAILED"):
        run(tmp_path, dev=CorruptsA(EXP, SETTINGS))


def test_verification_catches_collateral_change_elsewhere(tmp_path):
    class CorruptsLed(RecordingDevice):
        def write(self, buf):
            r = super().write(buf)
            if buf[2] == 0x23:
                self.rgb[0] ^= 0xFF
            return r
    with pytest.raises(S.Stage2Abort, match="VERIFICATION FAILED"):
        run(tmp_path, dev=CorruptsLed(EXP, SETTINGS))


def test_timeout_in_verify_is_reported_after_the_write(tmp_path):
    dev = device(fault={"drop_after": 23})
    t = transport(dev)
    st = S.State()
    with pytest.raises(TransportError, match="timeout"):
        S.run_stage2(t, REAL, tmp_path / "bk", yes, st, out=lambda *_: None)
    assert st.phase == "verifying" and cmds(dev).count(0x23) == 7 and len(dev.written) == 24


# ------------------------------------------------------------------ what can be sent
def test_allow_list_has_no_aa15_and_cap_is_33(tmp_path):
    dev = device()
    t = transport(dev)
    for pkt in P.settings_commit_packets(bytes(64)):
        with pytest.raises(P.ProtocolError):
            t.exchange(pkt)
    assert dev.written == []
    assert S.STAGE2_ALLOWED == {0x10, 0x11, 0x14, 0x22, 0x23} and S.STAGE2_PACKETS == 33
    assert not hasattr(S, "commit_step") and not hasattr(S, "settings_commit_packets")
    dev2, t2, _ = run(tmp_path)
    with pytest.raises(TransportError, match="cap"):
        t2.exchange(P.control_packet(P.CMD_BEGIN))
    assert len(dev2.written) == 33


def test_source_has_no_retry_construct_and_two_exchange_sites():
    src = (ROOT / "src" / "live_stage2.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "while " not in code and "retry(" not in code.lower() and "time.sleep" not in code
    assert code.count("transport.exchange(") == 2


def test_stage0_stage1_backups_and_fixture_are_untouched_by_planning():
    before = sha(REAL)
    S.build_plan(*S.load_stage0_baseline(REAL))
    assert sha(REAL) == before == S.APPROVED_STAGE0_BASELINE_SHA256
    orig = ROOT / "backups" / "rgb_backup_20261205_090749.json"
    if orig.exists():
        assert sha(orig) == S.APPROVED_STAGE0_BASELINE_SHA256


# ------------------------------------------------------------------ CLI
def test_dry_mode_prints_plan_and_imports_no_hid():
    code = ("import sys; sys.path.insert(0,'.'); import src.live_stage2 as s;"
            f"rc = s.main(['--baseline', r'{REAL}']); assert rc == 0 and 'hid' not in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
    assert "Digests: READ 744db02f   WRITE f7bd2ace   VERIFY 744db02f" in r.stdout and r.stdout.count(" OUT AA 23") == 7
    assert "#0000FF -> #FFFF00" in r.stdout and "must stay #00FFAA" in r.stdout and "DRY RUN" in r.stdout
    assert "not physically confirmed" in r.stdout


def test_no_key_or_colour_options():
    for extra in (["--key", "D"], ["--color", "FFFFFF"]):
        with pytest.raises(SystemExit):
            S.main(["--baseline", str(REAL)] + extra)


def run_main(monkeypatch, behaviour, tmp_path, answers=None):
    monkeypatch.setattr(S, "BACKUP_DIR", tmp_path / "live_bk")
    seq = answers or ["HUB CLOSED", "SEND 744db02f", "SEND f7bd2ace", "SEND 744db02f"]
    it = iter(seq)
    monkeypatch.setattr("builtins.input", lambda *_: next(it))
    hid = HidWith(behaviour)
    return S.main(["--baseline", str(REAL), "--live"], hid_module=hid), hid


def test_live_main_happy_path_with_fake(monkeypatch, tmp_path, capsys):
    dev = device()
    rc, hid = run_main(monkeypatch, DeviceAsBehaviour(dev), tmp_path)
    out = capsys.readouterr().out
    assert rc == 0 and hid.created[0].close_calls == 1 and hid.created[0].opened_path == MI01["path"]
    assert bytes(dev.rgb[138:141]) == YELLOW and "VERIFIED by read-back" in out and "NOT a physical" in out
    assert "A = #00FFAA (ok)" in out and "S = #FFFF00 (ok)" in out


def test_live_main_wrong_digest_or_missing_hub_closed_sends_no_write(monkeypatch, tmp_path):
    dev = device()
    rc, hid = run_main(monkeypatch, DeviceAsBehaviour(dev), tmp_path, ["HUB CLOSED", "SEND 744db02f", "SEND 7deefd99"])
    assert rc == 1 and 0x23 not in cmds(dev) and hid.created[0].close_calls == 1       # Stage 1's digest is not accepted
    opened = []
    monkeypatch.setattr(Mi01Transport, "open", lambda self: opened.append(1))
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    assert S.main(["--baseline", str(REAL), "--live"]) == 1 and opened == []


def test_live_main_ctrl_c_during_write_closes_device_and_warns(monkeypatch, tmp_path, capsys):
    class B(DeviceAsBehaviour):
        n = 0
        def write(self, b):
            B.n += 1
            if B.n == 16:
                raise KeyboardInterrupt()
            return self.dev.write(b)
    rc, hid = run_main(monkeypatch, B(device()), tmp_path)
    out = capsys.readouterr().out
    assert rc == 130 and hid.created[0].close_calls == 1
    assert "phase 'writing'" in out and "partially written" in out and "NOTHING further was sent" in out
