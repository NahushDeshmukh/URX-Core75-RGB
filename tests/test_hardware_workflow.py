"""H3: DeviceManager.disconnect() and the Qt-free DeviceWorkflow (simulation only: FakeKeyboard + SimTransport + Urx75Device).
No HID, no enumeration, no packets leave the process."""
import dataclasses
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from src.engine import Frame
from src.hardware import (CAP_CHOICES, DEFAULT_CAP, URX75_INFO, Authorizer, FaultKind, ConnectionState, DeviceManager, DeviceWorkflow, FakeFinder, FakeKeyboard,
                          HardwareError, PartialWriteError, Permission, RowKind, SimFault, SimTransport, Urx75Device, WriteOutcome, default_rgb)

ROOT = Path(__file__).resolve().parent.parent
S = ConnectionState
TOKEN = ("scene-1", "composite")
NEW = {"Esc": (1, 2, 3), "A": (4, 5, 6), "S": (7, 8, 9)}
READ = "READ 744db02f"


def wf(cap=DEFAULT_CAP):
    return DeviceWorkflow(cap=cap, wall_clock=lambda: 1_000_000.0)


def device_color(w, m):
    return tuple(default_rgb()[m.buffer_offset: m.buffer_offset + 3])


def frame_of(w, colors=None):
    base = {m.key_id: device_color(w, m) for m in w.profile.mappings}
    base.update(NEW if colors is None else colors)
    return w.profile.frame_from_key_colors(base)


def connected(w):
    assert w.connect().ok
    return w


def reviewed(w, frame=None, token=TOKEN):
    connected(w)
    r = w.review(frame if frame is not None else frame_of(w), w.read_phrase, source="Composite", token=token)
    assert r.ok, r.message
    return w


def applied(w, token=TOKEN):
    return w.apply(w.apply_phrase(), token)


# ================================================================== manager.disconnect()
def test_disconnect_drops_everything_and_enters_disconnected():
    kb = FakeKeyboard()
    finder = FakeFinder(kb)
    auth = Authorizer(lambda: 1000.0)
    m = DeviceManager(finder, auth, backup_sink=lambda s: "b")
    m.detect()
    m.read_state(auth.grant_read(READ))
    spare = auth.grant_read(READ)
    plan = m.prepare_apply(Frame.black(128).with_colors({0: (1, 2, 3), 45: (4, 5, 6), 46: (7, 8, 9)}), auth.grant_read(READ))
    ops = list(kb.ops)
    m.disconnect()
    assert m.state is S.DISCONNECTED and m.snapshot is None and m.verified_rgb is None and m.last_error is None
    assert finder.devices[0].closed and kb.ops == ops and auth.outstanding == 0       # sends nothing; every grant revoked
    with pytest.raises(Exception):
        auth.consume(spare, Permission.READ)
    with pytest.raises(HardwareError):                                               # the old plan is gone for good
        m.execute_apply(plan, auth.grant_write(f"SEND {plan.digest}", plan.target_rgb), fresh_read_grant=auth.grant_read(READ),
                        verify_read_grant=auth.grant_read(READ))
    with pytest.raises(HardwareError, match="detect"):                               # no automatic reconnect
        m.read_state(auth.grant_read(READ))
    assert m.detect() is S.DETECTED and kb.ops == ops                                # reconnect = the existing passive detect
    assert [t[1] for t in m.transitions][-2:] == [S.DISCONNECTED, S.DETECTED]


def test_disconnect_is_a_noop_when_there_is_nothing_to_disconnect_and_works_from_unknown():
    kb = FakeKeyboard()
    m = DeviceManager(FakeFinder(kb), Authorizer(lambda: 0.0), backup_sink=lambda s: "b")
    m.disconnect()
    assert m.state is S.IDLE and not kb.touched
    m.detect()
    m.disconnect()
    assert m.state is S.DISCONNECTED
    m.disconnect()
    assert m.state is S.DISCONNECTED and m.transitions[-1][2] == "disconnected by user"


# ================================================================== A. device panel states
def test_initial_status_is_idle_simulated_and_nothing_happened():
    w = wf()
    st = w.status()
    assert st.simulated and "Simulated" in st.device_name and st.state is S.IDLE
    assert st.connection == "Not connected" and st.sync == "Not read" and st.last_read == "not read yet"
    assert st.verification == "No apply yet" and st.cap == 100 and st.session_kind == "" and st.session_packets == 0 and st.session_budget == 0
    assert w.keyboard.ops == [] and w.finder.find_calls == 0 and w.finder.open_calls == 0 and w.auth.issued == 0


def test_cap_choices_and_validation():
    assert CAP_CHOICES == (100, 40, 30, 22) and DEFAULT_CAP == 100
    for bad in (0, 41, 44, True, "40", None):
        with pytest.raises(ValueError):
            wf(cap=bad)
    w = wf()
    w.set_cap(40)
    assert w.cap == 40
    with pytest.raises(ValueError):
        w.set_cap(99)


# ================================================================== B. simulated connect / disconnect / reconnect
def test_connect_is_passive():
    w = wf()
    r = w.connect()
    st = w.status()
    assert r.ok and st.state is S.DETECTED and st.connection == "Connected (simulated)" and st.sync == "Not read yet"
    assert w.keyboard.ops == [] and w.finder.open_calls == 0 and w.auth.issued == 0 and st.session_kind == ""


def test_explicit_disconnect_and_reconnect_use_detect_and_need_a_fresh_read():
    w = connected(wf())
    assert w.read_device(w.read_phrase).ok and w.device_colors is not None
    ops = list(w.keyboard.ops)
    assert w.disconnect().ok
    st = w.status()
    assert st.state is S.DISCONNECTED and st.connection == "Disconnected" and st.sync == "Not synchronized"
    assert w.device_colors is None and not w.has_plan and w.keyboard.ops == ops
    assert not w.read_device(w.read_phrase).ok and w.keyboard.ops == ops               # a read needs a connect first
    assert w.connect().ok and w.status().state is S.DETECTED and w.device_colors is None
    assert w.read_device(w.read_phrase).ok and w.status().state is S.SYNCED
    assert w.finder.open_calls == 2                                                    # a NEW simulated session


def test_connect_when_the_simulated_keyboard_is_unplugged():
    w = wf()
    w.unplug()
    r = w.connect()
    assert not r.ok and w.status().state is S.ABSENT and "not found" in w.status().connection
    w.replug()
    assert w.connect().ok


# ================================================================== C. explicit authorized read
def test_read_needs_the_exact_confirmation_phrase_and_issues_no_grant_otherwise():
    w = connected(wf())
    for bad in (None, "", "READ", "read 744db02f", "READ 00000000", "SEND 744db02f", w.read_phrase + " "):
        r = w.read_device(bad)
        assert not r.ok and "not confirmed" in r.message
    assert w.auth.issued == 0 and w.keyboard.ops == [] and w.finder.open_calls == 0
    assert w.read_phrase == READ
    r = w.read_device(READ)
    assert r.ok and w.auth.issued == 1 and len(w.keyboard.ops) == 11


def test_read_shows_the_simulated_colours_and_status():
    w = connected(wf())
    w.read_device(w.read_phrase)
    st = w.status()
    raw = default_rgb()
    assert st.state is S.SYNCED and st.sync.startswith("Synchronized") and st.last_read.startswith("OK at ")
    assert w.device_colors["Esc"] == tuple(raw[0:3]) and len(w.device_colors) == 16
    assert (st.session_kind, st.session_budget, st.session_packets, st.session_limit) == ("Read", 11, 11, 11)
    assert w.finder.transports[0].closed and w.manager._device is None                      # the read's own session is already closed


def test_read_before_connect_is_refused_without_a_grant():
    w = wf()
    r = w.read_device(w.read_phrase)
    assert not r.ok and "Connect" in r.message and w.auth.issued == 0


def test_read_failure_is_unknown_not_disconnected_and_clears_the_colours():
    w = connected(wf())
    w.read_device(w.read_phrase)
    w.arm_fault(SimFault.READ_TIMEOUT)
    r = w.read_device(w.read_phrase)
    st = w.status()
    assert not r.ok and "Timeout" in r.message
    assert st.state is S.UNKNOWN and st.connection == "Link not confirmed lost" and "UNKNOWN" in st.sync
    assert st.state is not S.DISCONNECTED and w.device_colors is None and st.last_read.startswith("FAILED")


# ================================================================== D. difference preview
def test_review_needs_confirmation_and_makes_no_plan_without_it():
    w = connected(wf())
    r = w.review(frame_of(w), None, source="Composite", token=TOKEN)
    assert not r.ok and not w.has_plan and w.auth.issued == 0 and w.keyboard.ops == []
    r = w.review(frame_of(w), "SEND 744db02f", source="Composite", token=TOKEN)
    assert not r.ok and w.auth.issued == 0


def test_review_rows_and_unmapped_preservation():
    w = reviewed(wf())
    v = w.review_view
    raw = default_rgb()
    assert v.source == "Composite" and v.captured_at == 1_000_000.0 and len(v.digest) == 8 and v.apply_budget == 33
    assert v.cap == 100 and v.review_packets == 11 and not v.cap_too_small
    assert [r.key_id for r in v.rows] == [m.key_id for m in sorted(w.profile.mappings, key=lambda m: m.led_index)] and len(v.rows) == 16
    assert {r.key_id for r in v.rows if r.writable} == {"Esc", "A", "S"}                # the existing eligibility rules, nothing wider
    assert v.will_change == 3 and set(v.changed_keys) == {"Esc", "A", "S"}
    assert v.not_writable == 13 and v.will_change + v.unchanged + v.not_writable == 16
    for r in v.rows:
        assert r.current == tuple(raw[r.offset: r.offset + 3])
        if r.writable:
            assert r.target == r.proposed
        else:
            assert r.kind is RowKind.NOT_WRITABLE and r.target == r.current          # preserved from the fresh read, never the scene's value
    assert v.unmapped_total == 128 - 16 == 112 and v.unmapped_preserved == 112


def test_unwritable_keys_asked_for_by_the_scene_are_not_written_and_unmapped_bytes_equal_the_fresh_read():
    w = connected(wf())
    f = frame_of(w, {**NEW, "D": (9, 9, 9), "Q": (8, 8, 8)})
    assert w.review(f, w.read_phrase, source="Composite", token=TOKEN).ok
    v = w.review_view
    d = next(r for r in v.rows if r.key_id == "D")
    assert d.proposed == (9, 9, 9) and d.target == d.current != d.proposed and not d.writable
    target = w._plan.target_rgb
    mapped_offsets = {o for m in w.profile.mappings for o in range(m.buffer_offset, m.buffer_offset + 3)}
    for i in range(384):
        if i not in mapped_offsets:
            assert target[i] == default_rgb()[i]                                        # nothing is invented for unknown LEDs


def test_review_with_nothing_to_change():
    w = connected(wf())
    same = frame_of(w, {m.key_id: device_color(w, m) for m in w.profile.mappings})
    r = w.review(same, w.read_phrase, source="Base", token=TOKEN)
    assert r.ok and "Nothing to apply" in r.message and not w.review_view.changes_anything
    v = applied(w)
    assert v.kind == "refused" and w.auth.issued == 1 and len(w.keyboard.ops) == 11


def test_review_is_a_fresh_authorized_read_on_the_manager():
    w = connected(wf())
    calls = []
    real = w.manager.prepare_apply
    w.manager.prepare_apply = lambda *a, **k: calls.append("prepare") or real(*a, **k)
    w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN)
    assert calls == ["prepare"] and w.auth.issued == 1 and len(w.keyboard.ops) == 11 and len(w.finder.transports[0].sent) == 11


def test_captured_frame_is_immutable_and_the_plan_follows_the_token():
    w = connected(wf())
    f = frame_of(w)
    snap = f.data
    w.review(f, w.read_phrase, source="Composite", token=("s1", "composite"))
    digest = w.review_view.digest
    assert hashlib.sha256(snap).hexdigest() == w.review_view.frame_sha256                 # captured once, at Review time
    with pytest.raises(Exception):
        f.data = b"x"                                                                      # Frame is frozen
    assert w.plan_is_current(("s1", "composite")) and not w.plan_is_current(("s2", "composite"))
    assert w.review_view.digest == digest


def test_scene_edit_and_preview_mode_change_invalidate_the_plan():
    for new_token in (("s2", "composite"), ("s1", "base")):
        w = reviewed(wf(), token=("s1", "composite"))
        assert not w.invalidate_if_changed(("s1", "composite")) and w.has_plan              # same scene, same mode: still valid
        assert w.invalidate_if_changed(new_token)
        assert not w.has_plan and w.review_view is None and w.apply_phrase() is None and "discarded" in w.status().plan_note
        v = w.apply("SEND whatever", new_token)
        assert v.kind == "refused" and w.auth.issued == 1 and len(w.keyboard.ops) == 11


def test_applying_an_outdated_plan_is_impossible_even_if_the_gui_forgot_to_invalidate():
    w = reviewed(wf(), token=("s1", "composite"))
    phrase = w.apply_phrase()
    v = w.apply(phrase, ("s1", "base"))                                                    # the token no longer matches
    assert v.kind == "refused" and "outdated" in v.detail and not w.has_plan
    assert w.auth.issued == 1 and w.keyboard.write_attempts == 0 and w.keyboard.chunks_applied == 0


# ================================================================== E. apply confirmation
def test_apply_needs_the_exact_typed_phrase_before_any_grant():
    w = reviewed(wf())
    issued, ops = w.auth.issued, len(w.keyboard.ops)
    d = w.review_view.digest
    for bad in (None, "", "SEND", f"send {d}", f"SEND {d} ", "SEND 00000000", f"READ {d}", d, READ):
        v = w.apply(bad, TOKEN)
        assert v.kind == "refused" and not v.verified and "Nothing was sent" in v.detail
    assert w.auth.issued == issued and len(w.keyboard.ops) == ops and w.has_plan         # still reviewable, nothing consumed
    assert w.apply_phrase() == f"SEND {d}"


def test_apply_without_a_plan_is_refused():
    w = connected(wf())
    v = w.apply("SEND 12345678", TOKEN)
    assert v.kind == "refused" and w.auth.issued == 0 and w.keyboard.ops == []


# ================================================================== F. results
def test_verified_apply_cap_100_finishes_the_whole_workflow():
    w = reviewed(wf(100))
    v = applied(w)
    st = w.status()
    assert v.kind == "verified" and v.verified and v.severity == "ok" and v.outcome is WriteOutcome.VERIFIED and v.state is S.SYNCED
    assert w.keyboard.rgb_bytes[0:3] == bytes(NEW["Esc"]) and w.keyboard.rgb_bytes[135:138] == bytes(NEW["A"])
    assert st.verification == "Verified (simulated)" and st.cap == 100
    assert (st.session_kind, st.session_budget, st.session_packets) == ("Apply", 33, 33)
    assert sum(len(t.sent) for t in w.finder.transports) == 44 and all(t.closed for t in w.finder.transports)
    assert w.device_colors["Esc"] == NEW["Esc"] and not w.has_plan and "review again" in st.plan_note
    assert w.auth.issued == 4                                                             # review READ + 2 READ + 1 WRITE


def test_apply_goes_only_through_the_manager():
    w = reviewed(wf())
    calls = []
    real = w.manager.execute_apply
    w.manager.execute_apply = lambda *a, **k: calls.append("execute") or real(*a, **k)
    before = sum(len(t.sent) for t in w.finder.transports)
    v = applied(w)
    assert calls == ["execute"] and v.verified and sum(len(t.sent) for t in w.finder.transports) - before == 33


def test_ack_without_apply_is_verification_failed():
    w = reviewed(wf())
    w.arm_fault(SimFault.ACK_WITHOUT_APPLY)
    v = applied(w)
    assert v.kind == "verification_failed" and v.acknowledged and not v.verified and v.severity == "bad"
    assert v.outcome is WriteOutcome.VERIFICATION_FAILED and w.status().state is S.UNKNOWN
    assert w.keyboard.rgb_bytes[0:3] != bytes(NEW["Esc"]) or w.keyboard.rgb_bytes[135:138] != bytes(NEW["A"])
    assert w.status().verification.startswith("Not verified") and w.device_colors is None


def test_readback_mismatch_is_verification_failed():
    w = reviewed(wf())
    w.arm_fault(SimFault.READBACK_MISMATCH)
    v = applied(w)
    assert v.kind == "verification_failed" and not v.verified and w.keyboard.rgb_bytes[0:3] == bytes(NEW["Esc"])
    assert w.status().state is S.UNKNOWN


@pytest.mark.parametrize("fault", [SimFault.WRITE_TIMEOUT, SimFault.WRITE_BAD_ACK])
def test_unconfirmed_write_failures_are_unknown_with_the_partial_warning(fault):
    w = reviewed(wf())
    w.arm_fault(fault)
    v = applied(w)
    st = w.status()
    assert v.kind == "unknown" and v.partial_possible and "PARTIAL STATE POSSIBLE" in v.detail and not v.verified and not v.acknowledged
    assert st.state is S.UNKNOWN and st.connection == "Link not confirmed lost" and w.auth.outstanding == 0
    assert w.keyboard.connected                                                            # nothing confirmed a disconnect


def test_confirmed_disconnect_during_the_write_is_disconnected_with_the_partial_warning():
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_DISCONNECT)
    v = applied(w)
    st = w.status()
    assert v.kind == "disconnected" and v.partial_possible and "PARTIAL STATE POSSIBLE" in v.detail and not v.verified
    assert st.state is S.DISCONNECTED and st.connection == "Disconnected" and st.sync == "Not synchronized"
    assert not w.keyboard.connected and w.device_colors is None and w.manager.snapshot is None


def test_unknown_and_disconnected_stay_distinct():
    a = reviewed(wf())
    a.arm_fault(SimFault.WRITE_TIMEOUT)
    applied(a)
    b = reviewed(wf())
    b.arm_fault(SimFault.WRITE_DISCONNECT)
    applied(b)
    sa, sb = a.status(), b.status()
    assert (sa.state, sb.state) == (S.UNKNOWN, S.DISCONNECTED)
    assert sa.connection != sb.connection and sa.sync != sb.sync
    assert not sb.sync.lower().startswith("synchron") and not sa.sync.lower().startswith("synchron")


def test_unplug_before_apply_is_a_not_sent_disconnected_result():
    w = reviewed(wf())
    w.unplug()
    v = applied(w)
    assert v.kind == "not_sent" and not v.verified and v.state is S.DISCONNECTED and w.keyboard.chunks_applied == 0


# ================================================================== G. old plan / fresh read after a failure
@pytest.mark.parametrize("fault", [SimFault.WRITE_TIMEOUT, SimFault.WRITE_DISCONNECT, SimFault.ACK_WITHOUT_APPLY, None])
def test_after_any_apply_the_old_plan_cannot_be_reused_and_a_fresh_authorized_review_is_needed(fault):
    w = reviewed(wf())
    old = w._plan
    w.arm_fault(fault)
    first = applied(w)
    assert not w.has_plan
    again = w.apply(f"SEND {old.digest}", TOKEN)
    assert again.kind == "refused" and again.detail.startswith("No plan")
    with pytest.raises(HardwareError):                                                     # and not through the manager either
        w.manager.execute_apply(old, w.auth.grant_write(f"SEND {old.digest}", old.target_rgb), fresh_read_grant=w.auth.grant_read(w.read_phrase),
                                verify_read_grant=w.auth.grant_read(w.read_phrase))
    if w.status().state is S.DISCONNECTED:
        w.replug()
        assert w.connect().ok
    w.arm_fault(None)
    writes = w.keyboard.write_attempts
    r = w.review(frame_of(w, {"Esc": (9, 9, 9), "A": (4, 5, 6), "S": (7, 8, 9)}), w.read_phrase, source="Composite", token=TOKEN)
    assert r.ok and w.has_plan and w.keyboard.write_attempts == writes                      # a review is a read, never a write
    assert first.kind != "refused"


def test_after_a_failure_no_apply_without_a_new_review_even_with_a_valid_phrase():
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_TIMEOUT)
    applied(w)
    chunks = w.keyboard.chunks_applied
    v = w.apply("SEND 7deefd99", TOKEN)
    assert v.kind == "refused" and w.keyboard.chunks_applied == chunks


# ================================================================== simulation controls
def test_reset_simulation_gives_a_fresh_synthetic_keyboard_and_no_state():
    w = reviewed(wf())
    applied(w)
    w.reset_simulation()
    st = w.status()
    assert st.state is S.IDLE and st.session_packets == 0 and st.session_kind == "" and not w.has_plan and w.device_colors is None and st.last_read == "not read yet"
    assert w.keyboard.rgb_bytes == default_rgb() and w.last_apply is None and w.auth.outstanding == 0


def test_cap_change_takes_effect_at_once_for_every_later_session():
    """No session is ever held open between actions, so a changed transport limit simply applies to the next operation."""
    w = connected(wf(100))
    w.read_device(w.read_phrase)
    assert w.finder.transports[0].max_packets == 11                                        # Read: min(budget 11, limit 100)
    w.set_cap(22)
    assert w.status().cap == 22 and w.cap == 22
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    assert w.finder.transports[1].max_packets == 11 and w.review_view.cap_too_small and w.review_view.cap == 22
    v = applied(w)
    assert w.finder.transports[2].max_packets == 22 and v.kind == "budget_refused"         # Apply asked for 33, the transport granted 22


def test_faults_are_one_shot_and_armed_state_is_visible():
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_TIMEOUT)
    assert w.status().armed_fault is SimFault.WRITE_TIMEOUT
    applied(w)
    assert w.status().armed_fault is None
    with pytest.raises(ValueError):
        w.arm_fault("timeout")


# ================================================================== hardware isolation
def test_workflow_uses_only_simulated_infrastructure():
    w = connected(wf())
    w.read_device(w.read_phrase)
    assert all(type(t) is SimTransport for t in w.finder.transports)
    assert w.manager._device is None                              # no session survives the read
    spare = w.finder.open(URX75_INFO, budget=11)
    assert isinstance(spare._inner, Urx75Device)                  # the recorder wraps the adapter, nothing else
    spare.close()
    import ast
    names = set()
    for node in ast.walk(ast.parse((ROOT / "src" / "hardware" / "workflow.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update((node.module or "").split("."))
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.update(a.name.split("."))
    assert not names & {"Mi01Transport", "hid", "hid_device", "enumerate_devices", "threading", "QTimer", "Thread", "PySide6", "gui"}


def test_workflow_in_a_clean_process_never_touches_hid():
    code = ("import sys; sys.path.insert(0, %r)\n"
            "class Poison:\n"
            "    def __getattr__(self, n): raise AssertionError('hid touched: ' + n)\n"
            "sys.modules['hid'] = Poison()\n"
            "from src.hardware import DeviceWorkflow, SimFault\n"
            "w = DeviceWorkflow(); w.connect(); w.read_device(w.read_phrase)\n"
            "f = w.profile.frame_from_key_colors({'Esc': (1, 2, 3), 'A': (4, 5, 6), 'S': (7, 8, 9)})\n"
            "w.review(f, w.read_phrase, source='Composite', token='t'); w.arm_fault(SimFault.WRITE_TIMEOUT); w.apply(w.apply_phrase(), 't')\n"
            "bad = [m for m in ('src.hid_device','src.hid_enumerate','src.recovery','src.live_stage0','src.live_stage1','src.live_stage2',"
            "'src.dry_run','PySide6','gui','threading') if m in sys.modules]\n"
            "assert not bad, bad\nassert isinstance(sys.modules['hid'], Poison)\nprint('ok')\n") % str(ROOT)
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


# ================================================================== partial-write detection is STRUCTURED (no message parsing)
@pytest.mark.parametrize("fault", [SimFault.WRITE_TIMEOUT, SimFault.WRITE_BAD_ACK, SimFault.WRITE_DISCONNECT])
def test_partial_state_comes_from_the_adapters_partial_write_error(fault):
    w = reviewed(wf())
    w.arm_fault(fault)
    v = applied(w)
    assert v.partial_possible and v.chunks_acknowledged == 0                                # the fault hits chunk 1 (Esc, offset 0)
    assert len(w.finder.partial_writes) == 1 and isinstance(w.finder.partial_writes[0], PartialWriteError)
    assert w.finder.partial_writes[0].disconnected is (fault is SimFault.WRITE_DISCONNECT)    # the adapter's confirmed-disconnect flag
    assert "0 of 7 chunks acknowledged" in v.detail and "PARTIAL STATE POSSIBLE" in v.detail


def test_a_partial_write_reports_how_many_chunks_were_acknowledged():
    w = reviewed(wf())
    w.faults.add(FaultKind.TIMEOUT, "AA23", nth=5, applied=True)                              # the 5th AA 23 is never acknowledged
    v = applied(w)
    assert v.partial_possible and v.chunks_acknowledged == 4 and "4 of 7 chunks acknowledged" in v.detail


def _nothing_partial(v):
    assert not v.partial_possible and v.chunks_acknowledged is None


def test_ordinary_failures_are_not_reported_as_partial_writes():
    for fault in (SimFault.ACK_WITHOUT_APPLY, SimFault.READBACK_MISMATCH):                   # whole write acknowledged: not partial
        w = reviewed(wf())
        w.arm_fault(fault)
        v = applied(w)
        _nothing_partial(v)
        assert v.kind == "verification_failed" and "PARTIAL" not in v.detail and w.finder.partial_writes == []
    w = reviewed(wf())
    _nothing_partial(applied(w))                                                              # verified
    w = reviewed(wf())
    w.unplug()
    v = applied(w)                                                                            # link gone before the write: nothing was sent
    _nothing_partial(v)
    assert v.kind == "not_sent" and "PARTIAL" not in v.detail
    w = reviewed(wf(22))
    v = applied(w)                                                                            # a transport that grants too little: refused, not partial
    _nothing_partial(v)
    assert v.kind == "budget_refused"


def test_a_failure_before_the_first_aa23_is_unknown_but_not_a_partial_write():
    w = connected(wf())
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    w.faults.add(FaultKind.TIMEOUT, "AA22", nth=10)                                           # the Apply's freshness read dies inside its AA 22 run
    v = applied(w)
    assert v.kind == "not_sent" and v.outcome is WriteOutcome.NOT_SENT and v.state is S.UNKNOWN
    _nothing_partial(v)
    assert "PARTIAL" not in v.detail and w.keyboard.chunks_applied == 0 and w.finder.partial_writes == []
    assert sum(1 for t in w.finder.transports for p in t.sent if p[1] == 0x23) == 0


def test_partial_detection_never_reads_the_manager_message():
    # a real partial write whose message is replaced by unrelated text is still reported as partial ...
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_TIMEOUT)
    real = w.manager.execute_apply
    w.manager.execute_apply = lambda *a, **k: dataclasses.replace(real(*a, **k), message="something unrelated")
    v = applied(w)
    assert v.partial_possible and v.kind == "unknown"
    # ... and a verified apply whose message contains the phrase is NOT partial
    w = reviewed(wf())
    real = w.manager.execute_apply
    w.manager.execute_apply = lambda *a, **k: dataclasses.replace(real(*a, **k), message="PARTIAL STATE POSSIBLE")
    v = applied(w)
    assert v.kind == "verified" and not v.partial_possible and v.verified


def test_partial_evidence_does_not_leak_into_a_later_apply():
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_TIMEOUT)
    assert applied(w).partial_possible and len(w.finder.partial_writes) == 1
    w.arm_fault(None)
    assert w.review(frame_of(w, {"Esc": (9, 9, 9), "A": (4, 5, 6), "S": (7, 8, 9)}), w.read_phrase, source="Composite", token=TOKEN).ok
    v = applied(w)
    assert v.kind == "verified" and not v.partial_possible and len(w.finder.partial_writes) == 1       # the old evidence is not re-used


def test_the_recorder_changes_no_behaviour_of_the_adapter():
    w = connected(wf())
    w.read_device(w.read_phrase)
    dev = w.finder.open(URX75_INFO, budget=11)
    assert type(dev).__name__ == "_RecordingDevice" and dev.info == dev._inner.info and dev.packets_remaining == dev._inner.packets_remaining == 11
    dev.close()
    assert [p[1] for p in w.finder.transports[0].sent] == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]   # same read group as before


# ================================================================== H4.1: per-operation sessions, exact budgets, pre-flight gate
def _sizes(w):
    return [len(t.sent) for t in w.finder.transports]


def _n23(w):
    return sum(1 for t in w.finder.transports for p in t.sent if p[1] == 0x23)


def _holds_target(w):
    k = w.keyboard.rgb_bytes
    return k[0:3] == bytes(NEW["Esc"]) and k[135:138] == bytes(NEW["A"]) and k[138:141] == bytes(NEW["S"])


def _no_session_left_open(w):
    assert all(t.closed for t in w.finder.transports) and w.manager._device is None


def test_the_budgets_are_exactly_11_11_and_33_taken_from_the_validated_groups():
    from src.hardware import APPLY_PACKETS, READ_PACKETS
    from src.controller import read_state_step, write_rgb_step
    from src.rgb_buffer import RgbBuffer
    assert READ_PACKETS == 11 == len(read_state_step().packets) == URX75_INFO.packets_per_read
    assert URX75_INFO.packets_per_write == 11 == len(write_rgb_step(RgbBuffer(bytes(384))).packets)
    assert APPLY_PACKETS == 33 == URX75_INFO.apply_budget and URX75_INFO.read_budget == 11 and URX75_INFO.write_and_verify_packets == 22


def test_scenario_1_read_read_review_apply():
    w = connected(wf())
    assert w.read_device(w.read_phrase).ok and w.read_device(w.read_phrase).ok
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    v = applied(w)
    assert _sizes(w) == [11, 11, 11, 33] and w.finder.budgets == [11, 11, 11, 33]               # no budget depends on earlier actions
    assert v.kind == "verified" and v.verified and w.manager.state is S.SYNCED and _holds_target(w)
    assert _n23(w) == 7 and not v.partial_possible
    _no_session_left_open(w)


def test_scenario_2_repeated_reviews_then_apply():
    w = connected(wf())
    for _ in range(4):
        assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    v = applied(w)
    assert _sizes(w) == [11, 11, 11, 11, 33] and v.kind == "verified" and _holds_target(w)
    _no_session_left_open(w)


def test_scenario_3_cancelled_review_then_review_then_apply():
    w = connected(wf())
    cancelled = w.review(frame_of(w), None, source="Composite", token=TOKEN)                   # the user cancelled the confirmation dialog
    assert not cancelled.ok and w.finder.open_calls == 0 and w.keyboard.ops == [] and w.auth.issued == 0
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    v = applied(w)
    assert _sizes(w) == [11, 33] and v.kind == "verified" and _holds_target(w)
    _no_session_left_open(w)


@pytest.mark.parametrize("cap", [100, 40])
def test_scenario_4_apply_with_sufficient_budget_even_under_todays_real_cap(cap):
    w = reviewed(wf(cap))
    assert not w.review_view.cap_too_small
    v = applied(w)
    assert _sizes(w) == [11, 33] and max(_sizes(w)) <= 40 and v.kind == "verified" and v.outcome is WriteOutcome.VERIFIED
    assert w.manager.state is S.SYNCED and w.manager.verified_rgb is not None and not v.partial_possible and v.severity == "ok"
    assert w.status().verification == "Verified (simulated)"
    _no_session_left_open(w)


@pytest.mark.parametrize("cap", [30, 22])
def test_scenario_5_insufficient_budget_is_refused_before_any_aa23_and_is_not_unknown(cap):
    w = reviewed(wf(cap))
    assert w.review_view.cap_too_small
    before_ops = list(w.keyboard.ops)
    v = applied(w)
    assert v.kind == "budget_refused" and v.outcome is WriteOutcome.NOT_SENT and v.severity == "warn"
    assert not v.acknowledged and not v.verified and not v.partial_possible and v.chunks_acknowledged is None
    assert v.state is S.SYNCED and w.manager.state is S.SYNCED and w.manager.state is not S.UNKNOWN
    assert _n23(w) == 0 and w.keyboard.chunks_applied == 0 and w.keyboard.write_attempts == 0 and w.keyboard.rgb_bytes == default_rgb()
    assert _sizes(w) == [11, 11]                                                                 # review + ONLY the freshness read; no AA 10 of the write
    assert w.keyboard.ops[len(before_ops):] == ["AA 10", "AA 14", "AA 14"] + ["AA 22"] * 7 + ["AA 11"]
    assert w.finder.open_calls == 2 and w.auth.outstanding == 0                                  # no retry, no recovery, nothing left to reuse
    assert "no AA 23 was sent" in v.detail and w.manager.snapshot is not None                    # the freshness read is the current, known state
    assert w.manager.verified_rgb is None and not w.has_plan
    _no_session_left_open(w)


def test_scenario_5b_the_refusal_is_structured_not_message_text():
    w = reviewed(wf(22))
    real = w.manager.execute_apply
    w.manager.execute_apply = lambda *a, **k: dataclasses.replace(real(*a, **k), message="unrelated text")
    assert applied(w).kind == "budget_refused"                                                   # decided by ApplyResult.budget_refused only
    w = reviewed(wf())
    real = w.manager.execute_apply
    w.manager.execute_apply = lambda *a, **k: dataclasses.replace(real(*a, **k), message="the session has 1 packets left")
    assert applied(w).kind == "verified"                                                         # the words alone never mean a refusal


def test_scenario_6_failure_during_the_freshness_read():
    w = connected(wf())
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    w.faults.add(FaultKind.TIMEOUT, "AA22", nth=10)
    v = applied(w)
    assert v.kind == "not_sent" and v.outcome is WriteOutcome.NOT_SENT and v.state is S.UNKNOWN and not v.partial_possible
    assert _n23(w) == 0 and w.keyboard.chunks_applied == 0 and w.manager.snapshot is None and w.auth.outstanding == 0
    assert _sizes(w) == [11, 6]                                                                  # review complete; the apply session stopped inside its read
    _no_session_left_open(w)


@pytest.mark.parametrize("fault,partial,state", [(SimFault.WRITE_TIMEOUT, True, S.UNKNOWN), (SimFault.WRITE_BAD_ACK, True, S.UNKNOWN),
                                                 (SimFault.WRITE_DISCONNECT, True, S.DISCONNECTED)])
def test_scenario_7_failure_during_the_rgb_write(fault, partial, state):
    w = reviewed(wf())
    w.arm_fault(fault)
    v = applied(w)
    assert v.partial_possible is partial and v.state is state and v.outcome is WriteOutcome.ABORTED and not v.verified
    assert w.manager.snapshot is None and w.manager.verified_rgb is None and w.auth.outstanding == 0
    assert len(w.finder.transports) == 2                                                         # no retry: no third session, nothing resent
    _no_session_left_open(w)


def test_scenario_8_failure_during_verification():
    w = connected(wf())
    assert w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN).ok
    w.faults.add(FaultKind.TIMEOUT, "AA22", nth=17)                                              # the verifying read's 3rd AA 22 (7 + 7 + 3)
    v = applied(w)
    assert v.kind == "unverified" and v.outcome is WriteOutcome.ACKNOWLEDGED_UNVERIFIED and v.acknowledged and not v.verified
    assert v.state is S.UNKNOWN and _holds_target(w) and _n23(w) == 7                            # written, but NOT proven
    assert w.manager.verified_rgb is None and w.status().verification.startswith("Not verified")
    _no_session_left_open(w)
    w = reviewed(wf())
    w.arm_fault(SimFault.READBACK_MISMATCH)
    v = applied(w)
    assert v.kind == "verification_failed" and not v.verified
    _no_session_left_open(w)


def test_scenario_9_disconnect_between_review_and_apply():
    w = reviewed(wf())
    w.unplug()
    v = applied(w)
    assert v.kind == "not_sent" and v.outcome is WriteOutcome.NOT_SENT and v.state is S.DISCONNECTED and not v.partial_possible
    assert _sizes(w) == [11] and _n23(w) == 0 and w.manager.snapshot is None and w.manager.verified_rgb is None
    assert w.finder.open_calls == 2 and len(w.finder.transports) == 1                            # the apply's session could not even be opened
    w.replug()
    assert w.manager.state is S.DISCONNECTED and not w.read_device(w.read_phrase).ok             # replugging reconnects nothing by itself
    assert w.finder.open_calls == 2 and w.connect().ok and w.read_device(w.read_phrase).ok       # explicit detect, then a fresh authorized read
    _no_session_left_open(w)


def test_scenario_9b_disconnect_inside_the_apply_session_before_the_write():
    w = reviewed(wf())
    w.faults.add(FaultKind.DISCONNECT, "AA10", nth=2)                                            # the apply session's very first packet
    v = applied(w)
    assert v.kind == "not_sent" and v.state is S.DISCONNECTED and _n23(w) == 0 and w.keyboard.chunks_applied == 0
    _no_session_left_open(w)


def test_scenario_10_a_failed_session_is_never_reused():
    w = reviewed(wf())
    w.arm_fault(SimFault.WRITE_TIMEOUT)
    assert applied(w).partial_possible
    failed = w.finder.transports[-1]
    w.arm_fault(None)
    n = len(failed.sent)
    assert w.review(frame_of(w, {"Esc": (9, 9, 9), "A": (4, 5, 6), "S": (7, 8, 9)}), w.read_phrase, source="Composite", token=TOKEN).ok
    assert w.finder.transports[-1] is not failed and len(failed.sent) == n and failed.closed      # a brand-new session; the failed one saw nothing more
    assert applied(w).kind == "verified"
    assert sum(1 for t in w.finder.transports if t is failed) == 1
    _no_session_left_open(w)


@pytest.mark.parametrize("fault", [None, SimFault.READ_TIMEOUT, SimFault.WRITE_TIMEOUT, SimFault.WRITE_BAD_ACK, SimFault.WRITE_DISCONNECT,
                                   SimFault.ACK_WITHOUT_APPLY, SimFault.READBACK_MISMATCH])
@pytest.mark.parametrize("cap", [100, 22])
def test_scenario_11_every_session_is_closed_on_every_exit_path(fault, cap):
    w = connected(wf(cap))
    w.arm_fault(fault if fault is SimFault.READ_TIMEOUT else None)
    w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN)
    _no_session_left_open(w)
    if w.has_plan:
        w.arm_fault(fault)
        applied(w)
        _no_session_left_open(w)
    w.disconnect()
    _no_session_left_open(w)


def test_scenario_12_a_new_session_never_reuses_a_stale_snapshot_or_plan():
    w = reviewed(wf())
    old_snapshot = w.manager.snapshot
    base = bytearray(w.keyboard.rgb_bytes)
    base[200] ^= 0xFF                                                                            # somebody else changed an unrelated LED after Review
    w.keyboard.rgb[:] = base
    v = applied(w)                                                                               # the freshness read in the NEW session sees it
    assert v.kind == "stale" and v.outcome is WriteOutcome.NOT_SENT and v.state is S.SYNCED and _n23(w) == 0
    assert w.manager.snapshot is not old_snapshot and w.manager.snapshot.rgb == bytes(base)       # the snapshot is the apply session's fresh read
    assert not w.has_plan and w.apply_phrase() is None
    assert applied(w).kind == "refused"                                                          # the consumed plan cannot be replayed
    assert w.finder.open_calls == 2                                                              # ... and replaying it opened no session at all
    _no_session_left_open(w)


def test_the_real_transport_cap_is_untouched_and_no_session_exceeds_it():
    from src.hid_device import MAX_PACKETS_PER_SESSION, Mi01Transport
    from src.hardware import SIM_DEFAULT_MAX_PACKETS
    assert MAX_PACKETS_PER_SESSION == SIM_DEFAULT_MAX_PACKETS == 40
    w = connected(wf())
    w.read_device(w.read_phrase)
    w.review(frame_of(w), w.read_phrase, source="Composite", token=TOKEN)
    applied(w)
    assert max(_sizes(w)) == 33 < MAX_PACKETS_PER_SESSION
    assert Mi01Transport.__init__.__defaults__[1] == 40                                          # the real default cap is exactly as before
