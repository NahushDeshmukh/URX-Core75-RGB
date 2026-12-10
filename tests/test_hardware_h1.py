"""H1: FakeDevice, SimTransport, fault injection and the DeviceManager state machine. Offline only: no HID, no packets leave the process."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

from src.controller import read_state_step, write_rgb_step
from src.engine import Frame
from src.hardware import (ALLOWED_TRANSITIONS, ApplyPlan, AuthorizationError, Authorizer, BadAcknowledgement, ConnectionState,
                          DeviceManager, FakeDevice, FakeFinder, FakeKeyboard, FaultKind, FaultPlan, HardwareError,
                          PartialWriteError, SimTransport, TransportDisconnected, TransportFault, TransportTimeout, WriteOutcome, default_rgb, write_digest)
from src.protocol import (CMD_WRITE_SETTINGS, ProtocolError, RGB_LAYOUT, RGB_LEN, chunk_packet, rgb_payload, validate_response)
from src.rgb_buffer import RgbBuffer

ROOT = Path(__file__).resolve().parent.parent
S = ConnectionState
NEW = {0: (1, 2, 3), 45: (4, 5, 6), 46: (7, 8, 9)}           # Esc, A, S
FRAME = Frame.black(128).with_colors(NEW)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, plan=None):
        self.kb = FakeKeyboard()
        self.plan = plan if plan is not None else FaultPlan()
        self.finder = FakeFinder(self.kb, self.plan)
        self.clock = Clock()
        self.auth = Authorizer(self.clock)
        self.backups = []
        self.writes_at_backup = []
        self.mgr = DeviceManager(self.finder, self.auth, backup_sink=self._sink)

    def _sink(self, snap):
        self.backups.append(snap)
        self.writes_at_backup.append(self.kb.write_attempts)
        return f"backup-{len(self.backups)}"

    def rg(self):
        return self.auth.grant_read("READ 744db02f")

    def wg(self, plan):
        return self.auth.grant_write(f"SEND {plan.digest}", plan.target_rgb)

    def ex(self, plan, wg, fresh=True, verify=True):
        """execute_apply with its two READ grants (freshness read, verifying read) issued unless given."""
        fr = self.rg() if fresh is True else fresh
        vr = self.rg() if verify is True else verify
        return self.mgr.execute_apply(plan, wg, fresh_read_grant=fr, verify_read_grant=vr)

    def plan_for(self, frame=FRAME):
        self.mgr.detect()
        return self.mgr.prepare_apply(frame, self.rg())

    def apply(self, frame=FRAME):
        p = self.plan_for(frame)
        return p, self.ex(p, self.wg(p))

    def expected(self):
        b = bytearray(default_rgb())
        for led, rgb in NEW.items():
            b[led * 3: led * 3 + 3] = bytes(rgb)
        return bytes(b)


# ================================================================== C: FakeDevice fault injection
def dev(plan=None, kb=None):
    kb = kb or FakeKeyboard()
    return kb, FakeDevice(kb, plan)


def test_fake_device_success_read_and_write():
    kb, d = dev()
    snap = d.read_state()
    assert snap.rgb == default_rgb() and snap.settings == bytes(64)
    target = bytes(reversed(default_rgb()))
    r = d.write_rgb(target)
    assert r.acknowledged and r.chunks_acknowledged == 7 and kb.rgb_bytes == target and kb.chunks_applied == 7
    assert d.read_state().rgb == target


def test_fake_device_timeout():
    kb, d = dev(FaultPlan().add(FaultKind.TIMEOUT, "read_state").add(FaultKind.TIMEOUT, "write_rgb"))
    with pytest.raises(TransportTimeout):
        d.read_state()
    with pytest.raises(TransportTimeout):
        d.write_rgb(bytes(RGB_LEN))
    assert kb.rgb_bytes == default_rgb()                          # nothing applied by default
    assert d.read_state().rgb == default_rgb()                    # each fault fires once


def test_fake_device_timeout_may_have_applied_the_write():
    kb, d = dev(FaultPlan().add(FaultKind.TIMEOUT, "write_rgb", applied=True))
    with pytest.raises(TransportTimeout):
        d.write_rgb(bytes(RGB_LEN))
    assert kb.rgb_bytes == bytes(RGB_LEN)                         # the caller cannot know: that is the point


def test_fake_device_disconnect():
    kb, d = dev(FaultPlan().add(FaultKind.DISCONNECT, "write_rgb"))
    with pytest.raises(TransportDisconnected):
        d.write_rgb(bytes(RGB_LEN))
    assert not kb.connected and kb.rgb_bytes == default_rgb()
    with pytest.raises(TransportDisconnected):
        d.read_state()


def test_fake_device_partial_write():
    kb, d = dev(FaultPlan().add(FaultKind.PARTIAL_WRITE, "write_rgb", chunks=3))
    target = bytes(RGB_LEN)
    with pytest.raises(PartialWriteError) as e:
        d.write_rgb(target)
    assert e.value.chunks_applied == 3 and isinstance(e.value, TransportFault)
    assert kb.rgb_bytes[:168] == target[:168] and kb.rgb_bytes[168:] == default_rgb()[168:] and not kb.connected


def test_fake_device_bad_ack():
    kb, d = dev(FaultPlan().add(FaultKind.BAD_ACK, "write_rgb").add(FaultKind.BAD_ACK, "read_state"))
    with pytest.raises(BadAcknowledgement):
        d.write_rgb(bytes(RGB_LEN))
    assert kb.rgb_bytes == default_rgb()
    with pytest.raises(BadAcknowledgement):
        d.read_state()


def test_fake_device_readback_mismatch():
    kb, d = dev(FaultPlan().add(FaultKind.READBACK_MISMATCH, "read_state", corrupt={5: 0x99}))
    bad = d.read_state().rgb
    assert bad[5] == 0x99 and bad[:5] + bad[6:] == default_rgb()[:5] + default_rgb()[6:]
    assert kb.rgb_bytes == default_rgb()                          # the device itself was fine; the read lied


def test_fake_device_ack_without_apply():
    kb, d = dev(FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "write_rgb"))
    r = d.write_rgb(bytes(RGB_LEN))
    assert r.acknowledged and kb.rgb_bytes == default_rgb()


def test_fault_plan_is_deterministic_and_scoped_by_occurrence():
    def run():
        kb, d = dev(FaultPlan().add(FaultKind.TIMEOUT, "read_state", nth=3))
        out = []
        for _ in range(4):
            try:
                d.read_state()
                out.append("ok")
            except TransportTimeout:
                out.append("timeout")
        return out
    assert run() == run() == ["ok", "ok", "timeout", "ok"]
    with pytest.raises(ValueError):
        FaultPlan().add(FaultKind.TIMEOUT, "read_state", nth=0)
    with pytest.raises(ValueError):
        FaultPlan().add("timeout", "read_state")


def test_closed_device_refuses_everything():
    kb, d = dev()
    d.close()
    with pytest.raises(HardwareError):
        d.read_state()
    assert not kb.touched


# ================================================================== C: SimTransport (packet level)
def run_group(tp, step):
    replies = []
    for p in step.packets:
        r = tp.exchange(p)
        validate_response(p, r)
        replies.append(r)
    return replies


def test_sim_transport_read_group_is_valid_and_returns_the_buffer():
    kb = FakeKeyboard()
    tp = SimTransport(kb)
    replies = run_group(tp, read_state_step())
    assert len(replies) == 11 and rgb_payload(replies[3:10]) == default_rgb()
    assert [p[1] for p in tp.sent] == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]


def test_sim_transport_write_group_applies_and_echoes():
    kb = FakeKeyboard()
    tp = SimTransport(kb)
    target = bytes(reversed(default_rgb()))
    replies = run_group(tp, write_rgb_step(RgbBuffer(target)))
    assert kb.rgb_bytes == target and rgb_payload(replies[3:10]) == target


def test_sim_transport_refuses_aa15_and_unknown_commands_without_sending():
    kb = FakeKeyboard()
    tp = SimTransport(kb)
    with pytest.raises(ProtocolError):
        tp.exchange(chunk_packet(CMD_WRITE_SETTINGS, 0, bytes(56)))
    with pytest.raises(ProtocolError):
        tp.exchange(bytes([0xAA, 0x3C]) + bytes(62))
    with pytest.raises(ProtocolError):
        tp.exchange(b"\x00" * 65)
    assert tp.sent == [] and not kb.touched


def test_sim_transport_timeout_disconnect_and_closed():
    kb = FakeKeyboard()
    tp = SimTransport(kb, FaultPlan().add(FaultKind.TIMEOUT, "AA22", nth=2).add(FaultKind.DISCONNECT, "AA11"))
    pk = read_state_step().packets
    for p in pk[:4]:
        tp.exchange(p)
    with pytest.raises(TransportTimeout):
        tp.exchange(pk[4])
    for p in pk[5:10]:
        tp.exchange(p)
    with pytest.raises(TransportDisconnected):
        tp.exchange(pk[10])
    with pytest.raises(TransportDisconnected):
        tp.exchange(pk[0])
    tp.close()
    with pytest.raises(HardwareError):
        tp.exchange(pk[0])


def test_sim_transport_disconnect_midway_leaves_a_partial_buffer():
    kb = FakeKeyboard()
    target = bytes(RGB_LEN)
    tp = SimTransport(kb, FaultPlan().add(FaultKind.DISCONNECT, "AA23", nth=4))
    pk = write_rgb_step(RgbBuffer(target)).packets
    with pytest.raises(TransportDisconnected):
        for p in pk:
            tp.exchange(p)
    assert kb.chunks_applied == 3 and kb.rgb_bytes[:168] == target[:168] and kb.rgb_bytes[168:] == default_rgb()[168:]


def test_sim_transport_partial_write_inside_a_chunk():
    kb = FakeKeyboard()
    tp = SimTransport(kb, FaultPlan().add(FaultKind.PARTIAL_WRITE, "AA23", nth=2, bytes=10))
    pk = write_rgb_step(RgbBuffer(bytes(RGB_LEN))).packets
    with pytest.raises(TransportDisconnected, match="10 of 56"):
        for p in pk:
            tp.exchange(p)
    assert kb.rgb_bytes[:56] == bytes(56) and kb.rgb_bytes[56:66] == bytes(10) and kb.rgb_bytes[66:] == default_rgb()[66:]


def test_sim_transport_bad_ack_is_detectable_by_the_existing_validator():
    kb = FakeKeyboard()
    tp = SimTransport(kb, FaultPlan().add(FaultKind.BAD_ACK, "AA10"))
    p = read_state_step().packets[0]
    r = tp.exchange(p)
    assert r[7] == 0x00
    with pytest.raises(ProtocolError, match="expected 0x55"):
        validate_response(p, r)


def test_sim_transport_readback_mismatch():
    kb = FakeKeyboard()
    tp = SimTransport(kb, FaultPlan().add(FaultKind.READBACK_MISMATCH, "AA22", nth=2, corrupt={60: 0xAB}))
    got = rgb_payload(run_group(tp, read_state_step())[3:10])
    assert got[60] == 0xAB and got != default_rgb() and kb.rgb_bytes == default_rgb()


def test_sim_transport_ack_without_apply_looks_valid_but_changes_nothing():
    kb = FakeKeyboard()
    target = bytes(RGB_LEN)
    tp = SimTransport(kb, FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "AA23", nth=3))
    replies = run_group(tp, write_rgb_step(RgbBuffer(target)))      # every reply passes validate_response
    assert len(replies) == 11
    off, n = RGB_LAYOUT[2]
    assert kb.rgb_bytes[off: off + n] == default_rgb()[off: off + n]
    assert kb.rgb_bytes != target


# ================================================================== H1: DeviceManager flows
def test_successful_apply_is_verified_and_preserves_everything_else():
    r = Rig()
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.VERIFIED and res.verified and res.acknowledged
    assert r.kb.rgb_bytes == r.expected() == plan.target_rgb
    assert r.mgr.state is S.SYNCED and r.mgr.verified_rgb == plan.target_rgb and r.mgr.snapshot.rgb == plan.target_rgb
    assert r.kb.write_attempts == 1 and r.kb.settings == bytearray(64)
    assert set(plan.written_leds) == {0, 45, 46} and len(plan.ignored_leds) >= 100


def test_backup_is_taken_before_the_write():
    r = Rig()
    r.apply()
    assert r.backups[0].rgb == default_rgb() and r.writes_at_backup == [0]


def test_ack_without_apply_is_not_verified():
    r = Rig(FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "write_rgb"))
    plan, res = r.apply()
    assert res.acknowledged and not res.verified and res.outcome is WriteOutcome.VERIFICATION_FAILED
    assert res.mismatched_offsets and set(res.mismatched_offsets) <= {0, 1, 2, 135, 136, 137, 138, 139, 140}
    assert r.mgr.state is S.UNKNOWN and r.mgr.verified_rgb is None and r.mgr.snapshot is None
    assert r.kb.rgb_bytes == default_rgb()


def test_readback_mismatch_after_a_real_write_is_reported_honestly():
    r = Rig(FaultPlan().add(FaultKind.READBACK_MISMATCH, "read_state", nth=3, corrupt={3: 0x77}))
    plan, res = r.apply()
    assert r.kb.rgb_bytes == plan.target_rgb                         # the device holds it, but we could not PROVE it
    assert res.outcome is WriteOutcome.VERIFICATION_FAILED and not res.verified and res.mismatched_offsets == (3,)
    assert r.mgr.state is S.UNKNOWN and r.mgr.verified_rgb is None


def test_settings_block_change_during_the_write_fails_verification():
    r = Rig()
    plan = r.plan_for()

    class Sneaky(FakeDevice):
        def read_state(self):
            if self.keyboard.reads == 2:                              # third read = the verifying one: settings change under us
                self.keyboard.settings[1] = 1
            return super().read_state()
    r.finder.open = lambda info, *, budget: Sneaky(r.kb, r.plan, info)      # operation sessions: the apply opens its OWN device
    res = r.ex(plan, r.wg(plan))
    assert res.outcome is WriteOutcome.VERIFICATION_FAILED and not res.verified and r.mgr.state is S.UNKNOWN


def test_write_timeout_aborts_without_retry():
    r = Rig(FaultPlan().add(FaultKind.TIMEOUT, "write_rgb"))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ABORTED and not res.acknowledged and not res.verified
    assert r.mgr.state is S.UNKNOWN and r.kb.write_attempts == 1       # no retry
    with pytest.raises(HardwareError, match="stale"):
        r.ex(plan, r.wg(plan))
    assert r.kb.write_attempts == 1


def test_write_disconnect():
    r = Rig(FaultPlan().add(FaultKind.DISCONNECT, "write_rgb"))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ABORTED and r.mgr.state is S.DISCONNECTED and r.kb.chunks_applied == 0
    assert r.mgr.snapshot is None and r.mgr.verified_rgb is None and r.auth.outstanding == 0


def test_partial_write_leaves_a_mixture_and_reports_it():
    r = Rig(FaultPlan().add(FaultKind.PARTIAL_WRITE, "write_rgb", chunks=1))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ABORTED and "PARTIAL" in res.message and r.mgr.state is S.DISCONNECTED
    assert r.kb.rgb_bytes[0:3] == bytes(NEW[0]) and r.kb.rgb_bytes[135:138] == default_rgb()[135:138]   # Esc written, A not


def test_bad_acknowledgement_on_write():
    r = Rig(FaultPlan().add(FaultKind.BAD_ACK, "write_rgb", applied=True))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ABORTED and not res.verified and r.mgr.state is S.UNKNOWN
    assert r.kb.rgb_bytes == plan.target_rgb and r.mgr.verified_rgb is None   # applied, but never claimed as verified


def test_verification_read_timeout_and_disconnect():
    r = Rig(FaultPlan().add(FaultKind.TIMEOUT, "read_state", nth=3))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ACKNOWLEDGED_UNVERIFIED and res.acknowledged and not res.verified and r.mgr.state is S.UNKNOWN
    r = Rig(FaultPlan().add(FaultKind.DISCONNECT, "read_state", nth=3))
    plan, res = r.apply()
    assert res.outcome is WriteOutcome.ACKNOWLEDGED_UNVERIFIED and not res.verified and r.mgr.state is S.DISCONNECTED


def test_read_faults():
    r = Rig(FaultPlan().add(FaultKind.TIMEOUT, "read_state"))
    r.mgr.detect()
    with pytest.raises(TransportTimeout):
        r.mgr.read_state(r.rg())
    assert r.mgr.state is S.UNKNOWN and r.mgr.snapshot is None
    assert r.mgr.read_state(r.rg()).rgb == default_rgb() and r.mgr.state is S.SYNCED     # a fresh authorized read recovers the knowledge
    r = Rig(FaultPlan().add(FaultKind.DISCONNECT, "read_state"))
    r.mgr.detect()
    with pytest.raises(TransportDisconnected):
        r.mgr.read_state(r.rg())
    assert r.mgr.state is S.DISCONNECTED


def test_policy_limits_what_is_written():
    r = Rig()
    frame = FRAME.with_colors({30: (200, 0, 0), 100: (0, 200, 0)})   # Q (capture-supported) and an unmapped LED
    plan, res = r.apply(frame)
    assert res.verified and r.kb.rgb_bytes == r.expected()           # only Esc/A/S changed
    assert 30 in plan.ignored_leds and 100 in plan.ignored_leds


# ------------------------------------------------------------------ authorization is enforced by the manager
def test_write_needs_a_valid_matching_single_use_grant():
    r = Rig()
    plan = r.plan_for()
    with pytest.raises(AuthorizationError):
        r.ex(plan, None)
    with pytest.raises(AuthorizationError):
        r.ex(plan, r.rg())                            # a READ grant is not a WRITE grant
    other = bytes(reversed(plan.target_rgb))
    with pytest.raises(AuthorizationError):
        r.ex(plan, r.auth.grant_write(f"SEND {write_digest(other)}", other))
    assert r.kb.write_attempts == 0
    g = r.wg(plan)
    assert r.ex(plan, g).verified
    assert r.kb.write_attempts == 1


def test_expired_write_grant_is_refused():
    r = Rig()
    plan = r.plan_for()
    g = r.wg(plan)
    r.clock.t += 121
    with pytest.raises(AuthorizationError, match="expired"):
        r.ex(plan, g)
    assert r.kb.write_attempts == 0


def test_reused_write_grant_is_refused():
    r = Rig()
    plan, _ = r.apply()
    g = r.wg(plan)
    p2 = r.mgr.prepare_apply(Frame.black(128).with_colors({0: (9, 9, 9)}), r.rg())
    g2 = r.wg(p2)
    assert r.ex(p2, g2).verified
    p3 = r.mgr.prepare_apply(Frame.black(128).with_colors({0: (8, 8, 8)}), r.rg())
    with pytest.raises(AuthorizationError):
        r.ex(p3, g2)
    assert r.kb.write_attempts == 2


def test_read_needs_a_grant_and_a_detected_device():
    r = Rig()
    with pytest.raises(HardwareError, match="detect"):
        r.mgr.read_state(r.rg())
    r.mgr.detect()
    for bad in (None, "READ 744db02f", object()):
        with pytest.raises(AuthorizationError):
            r.mgr.read_state(bad)
    g = r.rg()
    r.mgr.read_state(g)
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(g)                                          # single use
    assert r.kb.reads == 1


def test_stale_and_foreign_plans_are_refused():
    r = Rig()
    p1 = r.plan_for()
    r.mgr.read_state(r.rg())                                         # another read: p1 is stale now
    with pytest.raises(HardwareError, match="stale"):
        r.ex(p1, r.wg(p1))
    p2 = r.mgr.prepare_apply(FRAME, r.rg())
    r.clock.t += 301
    with pytest.raises(HardwareError, match="expired"):
        r.ex(p2, r.wg(p2))
    r2 = Rig()
    foreign = r2.plan_for()
    with pytest.raises(HardwareError, match="stale"):
        r.ex(foreign, r.wg(foreign))
    assert r.kb.write_attempts == 0


def test_nothing_to_write_and_backup_failures_stop_before_any_write():
    r = Rig()
    snap_frame = Frame.from_colors([tuple(default_rgb()[i * 3: i * 3 + 3]) for i in range(128)])
    plan = r.plan_for(snap_frame)
    assert not plan.changed
    with pytest.raises(HardwareError, match="nothing to write"):
        r.ex(plan, r.wg(plan))
    r = Rig()
    r.mgr._backup_sink = lambda s: (_ for _ in ()).throw(OSError("disk full"))
    r.mgr.detect()
    with pytest.raises(HardwareError, match="backup failed"):
        r.mgr.prepare_apply(FRAME, r.rg())
    r = Rig()
    r.mgr._backup_sink = None
    r.mgr.detect()
    with pytest.raises(HardwareError, match="no backup sink"):
        r.mgr.prepare_apply(FRAME, r.rg())
    assert r.kb.write_attempts == 0 and r.kb.reads == 0               # refused before even reading


def test_bad_frames_are_refused_before_reading():
    r = Rig()
    r.mgr.detect()
    for bad in (Frame.black(64), b"x", None):
        with pytest.raises(HardwareError):
            r.mgr.prepare_apply(bad, r.rg())
    assert r.kb.reads == 0


# ------------------------------------------------------------------ D: nothing happens by itself
def test_construction_does_nothing():
    r = Rig()
    assert r.mgr.state is S.IDLE and r.finder.find_calls == 0 and r.finder.open_calls == 0
    assert not r.kb.touched and r.mgr.transitions == [] and r.mgr.snapshot is None and r.auth.outstanding == 0


def test_startup_has_no_detection_read_write_or_sync_even_with_a_keyboard_present():
    r = Rig()
    for _ in range(3):                                               # nothing advances on its own
        assert r.mgr.state is S.IDLE
    assert (r.finder.find_calls, r.finder.open_calls, r.kb.reads, r.kb.write_attempts) == (0, 0, 0, 0)


def test_detect_is_passive():
    r = Rig()
    assert r.mgr.detect() is S.DETECTED and r.mgr.info.profile_id == "urx_core75_se"
    assert r.finder.find_calls == 1 and r.finder.open_calls == 0 and not r.kb.touched and r.mgr.snapshot is None


def test_detect_with_no_or_unsupported_device():
    r = Rig()
    r.finder.present = False
    assert r.mgr.detect() is S.ABSENT and r.mgr.info is None
    r.finder.present = True
    r.finder.info = type(r.finder.info)("not_a_registered_profile", 1, 2)
    assert r.mgr.detect() is S.ABSENT


def test_reconnect_never_writes_or_reads():
    r = Rig()
    r.apply()
    ops_before, writes_before = list(r.kb.ops), r.kb.write_attempts
    r.kb.unplug()
    r.mgr.notify_link_lost("unplugged")
    assert r.mgr.state is S.DISCONNECTED and r.mgr.snapshot is None and r.mgr.verified_rgb is None
    r.kb.plug()
    assert r.mgr.state is S.DISCONNECTED                             # plugging in changes nothing by itself
    assert r.mgr.detect() is S.DETECTED
    assert r.kb.ops == ops_before and r.kb.write_attempts == writes_before     # no packet since the disconnect
    assert r.mgr.snapshot is None and r.mgr.verified_rgb is None     # old knowledge is not trusted
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(None)


def test_no_automatic_recovery_after_a_partial_write_or_disconnect():
    r = Rig(FaultPlan().add(FaultKind.PARTIAL_WRITE, "write_rgb", chunks=1))
    r.apply()
    broken = r.kb.rgb_bytes
    r.kb.plug()
    r.mgr.detect()
    r.mgr.close()
    assert r.kb.rgb_bytes == broken and r.kb.write_attempts == 1       # nothing was restored or re-sent
    assert not [n for n in dir(r.mgr) if any(w in n.lower() for w in ("recover", "restore", "retry", "resync", "autosync"))]


def test_a_fault_revokes_outstanding_grants():
    r = Rig(FaultPlan().add(FaultKind.TIMEOUT, "write_rgb"))
    plan = r.plan_for()
    spare = r.rg()
    r.ex(plan, r.wg(plan))
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(spare)


def test_manager_never_sends_after_a_failed_apply_without_new_authorization():
    r = Rig(FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "write_rgb"))
    plan, res = r.apply()
    n_ops = len(r.kb.ops)
    with pytest.raises(HardwareError):
        r.ex(plan, r.wg(plan))
    assert len(r.kb.ops) == n_ops


# ------------------------------------------------------------------ state machine
def test_transition_table_is_complete_and_conservative():
    assert set(ALLOWED_TRANSITIONS) == set(S)
    assert S.SYNCED not in ALLOWED_TRANSITIONS[S.IDLE] and S.SYNCED not in ALLOWED_TRANSITIONS[S.DISCONNECTED]
    assert S.SYNCED not in ALLOWED_TRANSITIONS[S.ABSENT]
    assert ALLOWED_TRANSITIONS[S.DISCONNECTED] == {S.DISCONNECTED, S.DETECTED, S.ABSENT}   # reconnection goes through detect only


def test_illegal_transitions_raise():
    r = Rig()
    with pytest.raises(HardwareError, match="illegal state transition"):
        r.mgr._set(S.SYNCED, "test")
    r.mgr.detect()
    r.mgr._set(S.DISCONNECTED, "test")
    with pytest.raises(HardwareError, match="illegal"):
        r.mgr._set(S.SYNCED, "test")


def test_every_recorded_transition_is_legal_across_scenarios():
    scenarios = [FaultPlan(), FaultPlan().add(FaultKind.TIMEOUT, "write_rgb"), FaultPlan().add(FaultKind.DISCONNECT, "write_rgb"),
                 FaultPlan().add(FaultKind.ACK_WITHOUT_APPLY, "write_rgb"), FaultPlan().add(FaultKind.PARTIAL_WRITE, "write_rgb"),
                 FaultPlan().add(FaultKind.BAD_ACK, "write_rgb"), FaultPlan().add(FaultKind.READBACK_MISMATCH, "read_state", nth=3)]
    for plan in scenarios:
        r = Rig(plan)
        r.apply()
        r.kb.plug()
        r.mgr.detect()
        for a, b, _ in r.mgr.transitions:
            assert b in ALLOWED_TRANSITIONS[a], (a, b)


def test_path_idle_detected_synced_unknown_synced():
    r = Rig(FaultPlan().add(FaultKind.TIMEOUT, "read_state", nth=2))
    assert r.mgr.state is S.IDLE
    r.mgr.detect()
    r.mgr.read_state(r.rg())
    assert r.mgr.state is S.SYNCED
    with pytest.raises(TransportTimeout):
        r.mgr.read_state(r.rg())
    assert r.mgr.state is S.UNKNOWN
    r.mgr.read_state(r.rg())
    assert [(a.value, b.value) for a, b, _ in r.mgr.transitions] == [("idle", "detected"), ("detected", "synced"),
                                                                    ("synced", "unknown"), ("unknown", "synced")]


# ------------------------------------------------------------------ import isolation
BANNED_IN_HARDWARE = {"hid", "hid_device", "hid_enumerate", "recovery", "dry_run", "live_stage0", "live_stage1", "live_stage2", "gui",
                      "PySide6", "app", "threading", "atexit", "signal", "sched", "asyncio", "multiprocessing", "subprocess", "storage",
                      "models"}


def imported_components(path: Path) -> set:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.update(a.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            out.update((node.module or "").split("."))
            out.update(a.name for a in node.names)
    return out


def test_hardware_package_imports_no_transport_recovery_gui_or_timers():
    for path in (ROOT / "src" / "hardware").glob("*.py"):
        assert not imported_components(path) & BANNED_IN_HARDWARE, (path.name, imported_components(path) & BANNED_IN_HARDWARE)


# H3: the ONE intended consumer outside the hardware package. Exactly this file, nothing broader (it is loaded lazily by the window).
ALLOWED_HARDWARE_CONSUMERS = {"gui/device_panel.py"}


def test_nothing_else_imports_the_hardware_package_yet():
    offenders = []
    for base in ("src", "gui", "analysis"):
        for path in (ROOT / base).rglob("*.py"):
            if "hardware" in path.parts or path.relative_to(ROOT).as_posix() in ALLOWED_HARDWARE_CONSUMERS:
                continue
            if "hardware" in imported_components(path):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []                                           # engine, models, app, devices, recovery, stage scripts and GUI


def test_importing_the_hardware_package_loads_no_hid_transport_or_recovery():
    code = ("import sys; sys.path.insert(0, %r); sys.modules['hid'] = None\n"
            "import src.hardware\n"
            "bad = [m for m in ('hid','src.hid_device','src.hid_enumerate','src.recovery','src.live_stage0','src.live_stage1',"
            "'src.live_stage2','src.dry_run','gui','PySide6','threading') if m in sys.modules and sys.modules[m] is not None]\n"
            "assert not bad, bad\nprint('ok')\n") % str(ROOT)
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


def test_engine_does_not_import_hardware_and_hardware_is_the_only_new_dependency_direction():
    for path in (ROOT / "src" / "engine").glob("*.py"):
        assert "hardware" not in imported_components(path)
