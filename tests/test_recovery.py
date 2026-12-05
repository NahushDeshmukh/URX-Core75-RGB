"""Recovery (offline implementation) is tested ONLY against a simulated keyboard. No hid module, no hardware, no live mode.
The real pins (baseline hash, digests) are used throughout; the baseline is the byte-identical fixture copy, never the original."""
import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from src import protocol as P
from src import recovery as R
from src.controller import ExperimentAborted, write_rgb_step
from src.hid_device import TransportError
from src.rgb_buffer import RgbBuffer
from tests.test_live_stage1 import REAL, RecordingDevice, sha, tamper

ROOT = Path(__file__).resolve().parent.parent
BASE = R.load_baseline(REAL)
AQUA, YELLOW = bytes([0x00, 0xFF, 0xAA]), bytes([0xFF, 0xFF, 0x00])
SETTINGS = BASE.settings


def with_bytes(buf: bytes, off: int, val: bytes) -> bytes:
    b = bytearray(buf)
    b[off:off + len(val)] = val
    return bytes(b)


CURRENT = with_bytes(with_bytes(BASE.rgb.data, 135, AQUA), 138, YELLOW)        # the state after Stage 2: A and S differ


def transport(dev):
    t = R.make_transport(hid_module=object())
    t._dev = dev
    return t


def yes(step): return True
def count_ok(n): return True


def device(rgb=CURRENT, settings=SETTINGS, **kw):
    return RecordingDevice(rgb, settings, **kw)


def run(tmp_path, dev=None, confirm=yes, count=count_ok, **kw):
    dev = dev or device(backup_dir=tmp_path / "bk")
    t = transport(dev)
    st = R.State()
    lines = []
    try:
        R.run_recovery(t, REAL, tmp_path / "bk", confirm, count, st, out=lines.append, **kw)
    finally:
        st.lines = lines
    return dev, t, st


def cmds(dev): return [w[2] for w in dev.written]


READ_GROUP = [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]


def events(st): return [json.loads(p.read_text())["event"] for p in st.ledger]


# ------------------------------------------------------------------ baseline hash, tampering, immutability
def test_pins_are_the_documented_constants():
    assert R.APPROVED_BASELINE_SHA256 == "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"
    assert (R.APPROVED_READ_DIGEST, R.APPROVED_WRITE_DIGEST, R.APPROVED_VERIFY_DIGEST) == ("744db02f", "11407522", "744db02f")
    assert R.LIVE_RECOVERY_APPROVED is False and R.RECOVERY_PACKETS == 33
    assert R.RECOVERY_ALLOWED == frozenset({0x10, 0x11, 0x14, 0x22, 0x23})


def test_valid_baseline_loads_with_role_and_hash():
    assert BASE.role == "baseline" and len(BASE.rgb.data) == 384 and len(BASE.settings) == 64
    assert sha(REAL) == R.APPROVED_BASELINE_SHA256 and R.file_sha256(REAL) == R.APPROVED_BASELINE_SHA256
    assert BASE.rgb.data[135:138] == bytes([0xFF, 0, 0]) and BASE.rgb.data[138:141] == bytes([0, 0, 0xFF])
    real = ROOT / "backups" / "rgb_backup_20261205_090749.json"
    if real.exists():
        assert sha(real) == R.APPROVED_BASELINE_SHA256                       # the original on disk is untouched


@pytest.mark.parametrize("kw", [dict(rgb_byte=0), dict(rgb_byte=135), dict(rgb_byte=383), dict(settings_byte=0), dict(settings_byte=63),
                                dict(reformat=True)])
def test_tampered_or_reformatted_baseline_is_rejected(tmp_path, kw):
    p = tamper(tmp_path, **kw)
    with pytest.raises(R.RecoveryAbort, match="SHA-256"):
        R.load_baseline(p)
    assert R.main(["--baseline", str(p)]) == 2


def test_invalid_files_are_refused(tmp_path):
    (tmp_path / "x.json").write_text("not json")
    with pytest.raises(R.RecoveryAbort):
        R.load_snapshot(tmp_path / "x.json", "current")
    with pytest.raises(OSError):
        R.load_baseline(tmp_path / "missing.json")


def test_wrong_hash_is_rejected_before_any_device_is_touched(tmp_path):
    dev = device()
    with pytest.raises(R.RecoveryAbort, match="SHA-256"):
        R.run_recovery(transport(dev), tamper(tmp_path, rgb_byte=1), tmp_path / "bk", yes, count_ok, out=lambda *_: None)
    assert dev.written == [] and not (tmp_path / "bk").exists()


def test_baseline_file_is_never_modified_by_a_full_recovery_and_old_backups_survive(tmp_path):
    bk = tmp_path / "bk"
    bk.mkdir()
    old = bk / "rgb_backup_20200101_000000.json"
    old.write_text(REAL.read_text())
    before = (sha(REAL), sha(old), (ROOT / "tests" / "fixtures" / REAL.name).stat().st_mtime_ns)
    run(tmp_path, device(backup_dir=bk))
    assert (sha(REAL), sha(old), REAL.stat().st_mtime_ns) == before
    assert len(list(bk.glob("rgb_backup_*.json"))) == 2


def test_a_backup_path_equal_to_the_baseline_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "save_backup", lambda *a, **k: REAL)
    dev = device()
    with pytest.raises(R.RecoveryAbort, match="overwrite the original baseline"):
        run(tmp_path, dev)
    assert 0x23 not in cmds(dev)


# ------------------------------------------------------------------ LED-level differences
def test_diff_reports_exact_leds_offsets_and_key_names():
    d = R.diff_buffers(BASE.rgb, RgbBuffer(CURRENT))
    assert [(x.led, x.offset, x.key) for x in d] == [(45, 135, "A"), (46, 138, "S")]
    assert d[0].baseline == (0xFF, 0, 0) and d[0].current == (0, 0xFF, 0xAA) and d[1].baseline == (0, 0, 0xFF) and d[1].current == (0xFF, 0xFF, 0)
    text = R.format_diff(d)
    assert "2 LED(s) differ" in text and "key A" in text and "#00FFAA -> baseline #FF0000" in text and "#FFFF00 -> baseline #0000FF" in text
    assert R.diff_buffers(BASE.rgb, BASE.rgb) == [] and "No LED differs" in R.format_diff([])
    unmapped = R.diff_buffers(BASE.rgb, RgbBuffer(with_bytes(BASE.rgb.data, 3, b"\x01\x02\x03")))
    assert [(x.led, x.key) for x in unmapped] == [(1, None)] and "(unmapped)" in R.format_diff(unmapped)


def test_snapshot_roles_stay_separate_and_hashes_differ():
    cur = R.Snapshot("current", RgbBuffer(CURRENT), SETTINGS)
    assert BASE.role == "baseline" and cur.role == "current" and cur.rgb_sha256 != BASE.rgb_sha256
    with pytest.raises(R.RecoveryAbort):
        R.Snapshot("current", RgbBuffer(CURRENT), b"short")
    with pytest.raises(R.RecoveryAbort, match="baseline snapshot"):
        R.build_plan(cur)


# ------------------------------------------------------------------ exact packets, allow-list, digest, no AA 15
def test_recovery_packet_sequence_digest_and_contents():
    plan = R.build_plan(BASE)
    pk = plan.write.packets
    assert [p[1] for p in pk] == R.WRITE_SEQUENCE and plan.write.digest == "11407522"
    assert (plan.read.digest, plan.verify.digest) == ("744db02f", "744db02f")
    assert P.rgb_payload(pk[3:10]) == BASE.rgb.data
    assert pk == write_rgb_step(BASE.rgb).packets                                  # same builder as every validated write
    assert [p[1] for p in plan.read.packets] == READ_GROUP == [p[1] for p in plan.verify.packets]


def test_the_write_digest_does_not_depend_on_the_current_keyboard_state(tmp_path):
    for rgb in (CURRENT, with_bytes(CURRENT, 0, b"\x07"), bytes(384)):
        dev = device(rgb=rgb)
        run(tmp_path / hashlib.md5(rgb).hexdigest()[:6], dev)
        sent = [w for w in dev.written if w[2] == 0x23]
        assert len(sent) == 7 and hashlib.sha256(b"".join(w[1:] for w in dev.written[11:22])).hexdigest()[:8] == "11407522"


def test_audit_rejects_tampered_packets_aa15_and_wrong_digest():
    plan = R.build_plan(BASE)
    from dataclasses import replace
    bad = list(plan.write.packets)
    p = bytearray(bad[3]); p[8] ^= 1; bad[3] = bytes(p)
    with pytest.raises(R.RecoveryAbort):
        R.audit_write_step(replace(plan.write, packets=bad), BASE)
    with pytest.raises(P.ProtocolError):                                           # AA 15 can never be in the group
        R.audit_write_step(replace(plan.write, packets=bad[:3] + P.settings_commit_packets(bytes(64)) + bad[10:]), BASE)
    other = write_rgb_step(RgbBuffer(CURRENT))
    with pytest.raises(R.RecoveryAbort, match="not byte-identical"):
        R.audit_write_step(other, BASE)


def test_transport_refuses_aa15_and_everything_outside_the_allow_list():
    dev = device()
    t = transport(dev)
    for pkt in P.settings_commit_packets(bytes(64)):
        with pytest.raises(P.ProtocolError):
            t.exchange(pkt)
    with pytest.raises(P.ProtocolError):
        t.exchange(bytes([0xAA, 0x3C]) + bytes(62))
    assert dev.written == []
    src = (ROOT / "src" / "recovery.py").read_text(encoding="utf-8")
    assert "settings_commit_packets" not in src.split('"""', 2)[2] and "commit_step" not in src.split('"""', 2)[2]


def test_digest_constants_are_enforced_during_plan_construction(monkeypatch):
    for const, name in (("APPROVED_WRITE_DIGEST", "WRITE"), ("APPROVED_READ_DIGEST", "READ"), ("APPROVED_VERIFY_DIGEST", "VERIFY")):
        with monkeypatch.context() as m:
            m.setattr(R, const, "deadbeef")
            with pytest.raises(R.RecoveryAbort, match="digest"):
                R.build_plan(BASE)


def test_transport_has_the_recovery_allow_list_and_packet_cap(tmp_path):
    dev, t, _ = run(tmp_path)
    assert len(dev.written) == 33 and 0x15 not in cmds(dev)
    with pytest.raises(TransportError, match="cap"):
        t.exchange(P.control_packet(P.CMD_BEGIN))
    assert len(dev.written) == 33


def test_a_transport_with_another_allow_list_is_refused(tmp_path):
    from src.hid_device import Mi01Transport
    t = Mi01Transport(hid_module=object(), max_packets=33, allowed=P.ALLOWED_DEFAULT | {0x15})   # AA 15 allowed: must be refused
    t._dev = device()
    with pytest.raises(R.RecoveryAbort, match="allow-list"):
        R.run_recovery(t, REAL, tmp_path / "bk", yes, count_ok, out=lambda *_: None)


# ------------------------------------------------------------------ happy path, ordering, ledger
def test_successful_recovery_on_a_fake_keyboard(tmp_path):
    dev, t, st = run(tmp_path)
    assert cmds(dev) == READ_GROUP + R.WRITE_SEQUENCE + READ_GROUP and len(dev.written) == 33
    assert all(w[0] == 0 and len(w) == 65 for w in dev.written)
    assert bytes(dev.rgb) == BASE.rgb.data and bytes(dev.settings) == SETTINGS
    assert st.phase == "done" and st.verified is True and [d.led for d in st.diff] == [45, 46]
    assert any("VERIFIED by read-back" in l for l in st.lines) and any("does not by itself prove" in l for l in st.lines)
    assert events(st) == ["pre_recovery_backup", "recovery_write_started", "recovery_verified"]
    assert [d["outcome"] for d in t.diag] == ["ok"] * 33


def test_fresh_backup_exists_before_the_first_aa23_and_holds_the_current_state(tmp_path):
    dev, t, st = run(tmp_path)
    assert dev.backups_at_first_aa23 and len(dev.backups_at_first_aa23) == 1
    d = json.loads(dev.backups_at_first_aa23[0].read_text())
    assert bytes.fromhex(d["rgb_hex"]) == CURRENT and bytes.fromhex(d["settings_hex"]) == SETTINGS
    assert st.backup == dev.backups_at_first_aa23[0] and R.file_sha256(REAL) == R.APPROVED_BASELINE_SHA256


def test_partial_state_start_is_recoverable(tmp_path):
    partial = BASE.rgb.data[:200] + CURRENT[200:] if False else with_bytes(CURRENT, 300, b"\x11\x22\x33")
    dev, t, st = run(tmp_path, device(rgb=partial))
    assert bytes(dev.rgb) == BASE.rgb.data and [d.led for d in st.diff] == [45, 46, 100]


# ------------------------------------------------------------------ gates: nothing is written
def test_settings_mismatch_refuses_recovery_and_writes_nothing(tmp_path):
    other = bytes([SETTINGS[0] ^ 1]) + SETTINGS[1:]
    dev = device(settings=other)
    with pytest.raises(R.RecoveryAbort, match="settings block differs"):
        run(tmp_path, dev)
    assert cmds(dev) == READ_GROUP and bytes(dev.rgb) == CURRENT and not (tmp_path / "bk").exists()


def test_settings_changing_between_reads_stops_before_any_aa23(tmp_path):
    dev = device(fault={"change_settings_after_read": True})
    with pytest.raises(R.RecoveryAbort, match="settings"):
        run(tmp_path, dev)
    assert 0x23 not in cmds(dev)


def test_already_at_baseline_writes_nothing_and_makes_no_backup(tmp_path):
    dev = device(rgb=BASE.rgb.data)
    _, _, st = run(tmp_path, dev)
    assert st.phase == "already_at_baseline" and st.diff == [] and cmds(dev) == READ_GROUP
    assert not (tmp_path / "bk").exists() and st.ledger == []
    assert any("NOTHING WRITTEN" in l for l in st.lines)


def test_read_must_be_confirmed_first(tmp_path):
    dev = device()
    with pytest.raises(ExperimentAborted):
        run(tmp_path, dev, confirm=lambda s: False)
    assert dev.written == []


def test_wrong_differing_led_count_aborts_before_backup_and_write(tmp_path):
    seen = []
    def count(n):
        seen.append(n)
        return False
    dev = device()
    with pytest.raises(ExperimentAborted, match="count"):
        run(tmp_path, dev, count=count)
    assert seen == [2] and cmds(dev) == READ_GROUP and not (tmp_path / "bk").exists()


def test_the_differing_leds_are_displayed_before_the_count_is_requested(tmp_path):
    order = []
    def count(n):
        order.append("count")
        return True
    dev = device()
    t = transport(dev)
    R.run_recovery(t, REAL, tmp_path / "bk", yes, count, out=lambda s: order.append("diff") if "differ" in str(s) else None)
    assert order[:2] == ["diff", "count"]


def test_declined_write_confirmation_leaves_a_backup_but_sends_no_aa23(tmp_path):
    dev = device()
    with pytest.raises(ExperimentAborted, match="write step not confirmed"):
        run(tmp_path, dev, confirm=lambda s: s.kind != "write_rgb")
    assert cmds(dev) == READ_GROUP and bytes(dev.rgb) == CURRENT and len(list((tmp_path / "bk").glob("rgb_backup_*.json"))) == 1


def test_each_step_confirmation_is_requested_in_order(tmp_path):
    seen = []
    def confirm(step):
        seen.append(step.name.split(":")[0]); return True
    run(tmp_path, confirm=confirm)
    assert seen == ["RECOVERY 1", "RECOVERY 3", "RECOVERY 4"]


def test_stale_input_aborts_before_anything_is_sent(tmp_path):
    dev = device()
    dev.queue.append(bytes(64))
    with pytest.raises(R.RecoveryAbort, match="already pending"):
        run(tmp_path, dev)
    assert dev.written == []


# ------------------------------------------------------------------ anomalies: stop at once, no retry
@pytest.mark.parametrize("fault,needle,at", [({"drop_after": 16}, "timeout", 17), ({"short_write_at": 15}, "short", 16),
                                              ({"bad_reply_at": 18}, "unexpected reply", 19)])
def test_timeout_short_write_and_bad_reply_during_the_write_stop_immediately(tmp_path, fault, needle, at):
    dev = device(fault=fault, backup_dir=tmp_path / "bk")
    st = R.State()
    with pytest.raises(TransportError, match=needle):
        R.run_recovery(transport(dev), REAL, tmp_path / "bk", yes, count_ok, st, out=lambda *_: None)
    assert len(dev.written) == at                                                   # nothing after the failing packet: no retry
    assert 0x15 not in cmds(dev) and st.phase == "writing"
    assert "PARTIAL" in R.RECOVERY["writing"] and "nothing will be retried" in R.RECOVERY["writing"]
    assert events(st) == ["pre_recovery_backup", "recovery_write_started", "recovery_interrupted"]


def test_interrupted_write_leaves_a_partial_state_and_is_never_completed_automatically(tmp_path):
    start = with_bytes(CURRENT, 0, b"")                                 # LED 0 also differs, so chunk 0 matters
    dev = device(rgb=start, fault={"drop_after": 15}, backup_dir=tmp_path / "bk")  # chunks 0 and 1 reach the keyboard, then silence
    st = R.State()
    with pytest.raises(TransportError, match="timeout"):
        R.run_recovery(transport(dev), REAL, tmp_path / "bk", yes, count_ok, st, out=lambda *_: None)
    assert len(dev.written) == 16 and cmds(dev).count(0x23) == 2
    assert bytes(dev.rgb)[:112] == BASE.rgb.data[:112] and bytes(dev.rgb)[135:141] == CURRENT[135:141]   # partial: A and S not yet restored
    assert bytes(dev.rgb) != BASE.rgb.data and bytes(dev.rgb) != start
    rec = json.loads(st.ledger[-1].read_text())
    assert rec["event"] == "recovery_interrupted" and rec["phase"] == "writing"


def test_ctrl_c_during_the_write_is_recorded_and_propagates(tmp_path):
    class KB(RecordingDevice):
        def write(self, buf):
            if len(self.written) == 15:
                raise KeyboardInterrupt()
            return super().write(buf)
    dev = KB(CURRENT, SETTINGS)
    st = R.State()
    with pytest.raises(KeyboardInterrupt):
        R.run_recovery(transport(dev), REAL, tmp_path / "bk", yes, count_ok, st, out=lambda *_: None)
    assert st.phase == "writing" and events(st)[-1] == "recovery_interrupted"


def test_acknowledged_but_unapplied_write_fails_verification_without_retry(tmp_path):
    dev = device(apply_writes=False)
    with pytest.raises(R.RecoveryAbort, match="RECOVERY FAILED"):
        _, _, st = run(tmp_path, dev)
    assert cmds(dev).count(0x23) == 7 and len(dev.written) == 33                    # exactly one write group
    assert bytes(dev.rgb) == CURRENT


def test_verification_mismatch_is_recorded_and_never_reported_as_success(tmp_path):
    dev = device(apply_writes=False)
    st = R.State()
    with pytest.raises(R.RecoveryAbort, match="RECOVERY FAILED"):
        R.run_recovery(transport(dev), REAL, tmp_path / "bk", yes, count_ok, st, out=lambda *_: None)
    assert st.verified is False and st.phase == "verifying"
    assert events(st)[-1] == "recovery_verification_failed" and "recovery_verified" not in events(st)
    assert R.last_applied(tmp_path / "bk") is None


def test_timeout_in_the_verify_read_is_reported_after_the_write(tmp_path):
    dev = device(fault={"drop_after": 23})
    st = R.State()
    with pytest.raises(TransportError, match="timeout"):
        R.run_recovery(transport(dev), REAL, tmp_path / "bk", yes, count_ok, st, out=lambda *_: None)
    assert st.phase == "verifying" and cmds(dev).count(0x23) == 7 and len(dev.written) == 24


def test_source_has_no_retry_loop_and_no_extra_exchange_site():
    src = (ROOT / "src" / "recovery.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "while " not in code and "retry(" not in code.lower() and "time.sleep" not in code
    assert code.count("transport.exchange(") == 2                                    # _run_group + the write loop, nothing else


# ------------------------------------------------------------------ ledger: append-only
def test_ledger_records_are_new_files_and_never_overwrite(tmp_path):
    a = R.write_ledger_record(tmp_path, "pre_recovery_backup", x=1)
    b = R.write_ledger_record(tmp_path, "pre_recovery_backup", x=2)
    assert a != b and json.loads(a.read_text())["x"] == 1 and json.loads(b.read_text())["x"] == 2
    before = {p.name: sha(p) for p in tmp_path.iterdir()}
    R.write_ledger_record(tmp_path, "recovery_verified", x=3)
    assert all(sha(tmp_path / n) == h for n, h in before.items())                    # earlier records untouched
    assert [r["event"] for r in R.read_ledger(tmp_path)][-1] == "recovery_verified" and R.last_applied(tmp_path)["x"] == 3


def test_last_applied_comes_only_from_a_verified_recovery(tmp_path):
    assert R.last_applied(tmp_path) is None
    R.write_ledger_record(tmp_path, "recovery_write_started")
    R.write_ledger_record(tmp_path, "recovery_verification_failed")
    assert R.last_applied(tmp_path) is None
    _, _, st = run(tmp_path)
    assert R.last_applied(tmp_path / "bk")["event"] == "recovery_verified"


# ------------------------------------------------------------------ live recovery is NOT exposed
def test_no_live_mode_and_the_real_hid_module_is_refused():
    with pytest.raises(R.RecoveryAbort, match="NOT approved"):
        R.make_transport()
    with pytest.raises(SystemExit):
        R.main(["--baseline", str(REAL), "--live"])
    src = (ROOT / "src" / "recovery.py").read_text(encoding="utf-8")
    assert '"--live"' not in src and "import hid" not in src and "hid.enumerate" not in src


def test_dry_mode_prints_the_plan_and_offline_comparison_and_imports_no_hid():
    cur = ROOT / "backups" / "rgb_backup_20261205_094054.json"
    cur = cur if cur.exists() else REAL
    code = ("import sys; sys.path.insert(0,'.'); import src.recovery as r;"
            f"rc = r.main(['--baseline', r'{REAL}', '--current', r'{cur}']); assert rc == 0 and 'hid' not in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
    assert "NOT approved" in r.stdout and "Digests: READ 744db02f   WRITE 11407522   VERIFY 744db02f" in r.stdout
    assert r.stdout.count(" OUT AA 23") == 7 and "DRY RUN" in r.stdout and "OFFLINE COMPARISON" in r.stdout


def test_dry_comparison_shows_the_differing_led_and_settings_warning(tmp_path):
    d = json.loads(REAL.read_text())
    st = bytearray.fromhex(d["settings_hex"]); st[0] ^= 1
    p = tmp_path / "cur.json"
    p.write_text(json.dumps({"rgb_hex": CURRENT.hex(), "settings_hex": st.hex()}))
    r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0,'.'); import src.recovery as r;"
                        f"r.main(['--baseline', r'{REAL}', '--current', r'{p}'])"], cwd=ROOT, capture_output=True, text=True)
    assert "2 LED(s) differ" in r.stdout and "would REFUSE" in r.stdout


# ------------------------------------------------------------------ engine / recovery independence
def _imports(py: Path) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out.append(("." * node.level) + (node.module or ""))
    return out


def test_recovery_does_not_import_the_engine_or_gui_and_the_engine_does_not_import_recovery():
    for n in _imports(ROOT / "src" / "recovery.py"):
        assert not n.startswith(("src.engine", "gui", "PySide6", "analysis", "hid")), n
    for py in (ROOT / "src" / "engine").glob("*.py"):
        for n in _imports(py):
            assert "recovery" not in n, (py.name, n)


def test_importing_recovery_loads_no_engine_gui_or_hid_module_and_vice_versa():
    code = ("import sys; sys.path.insert(0, '.'); import src.recovery;"
            "bad = [m for m in sys.modules if m in ('hid', 'PySide6') or m.startswith(('src.engine', 'gui'))]; assert not bad, bad;"
            "import src.engine; assert 'src.recovery' in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr
    code2 = ("import sys; sys.path.insert(0, '.'); import src.engine; assert 'src.recovery' not in sys.modules; print('ok')")
    r2 = subprocess.run([sys.executable, "-I", "-c", code2], cwd=ROOT, capture_output=True, text=True)
    assert r2.returncode == 0 and "ok" in r2.stdout, r2.stderr
