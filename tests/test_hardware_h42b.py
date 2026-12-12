"""H4.2b: DeviceManager must fail safely when the device, adapter or transport does something UNEXPECTED (a TransportError or bare OSError
that no adapter translated, an arbitrary RuntimeError, KeyboardInterrupt, SystemExit, a failing open() or close()).

Offline only: FakeKeyboard + scripted devices/finders, and a real `Urx75Device` over a real `SimTransport` whose `exchange` is wrapped to
raise at a chosen packet. No `hid`, no enumeration, no USB.

For every failure the helper `assert_failed_safe` checks the invariants: the manager is not SYNCED, no snapshot / verified buffer / plan
survives, no grant is left alive, the session was closed exactly once per open, and nothing further was transmitted.
"""
import pytest

from src.engine import Frame
from src.hardware import (Authorizer, AuthorizationError, ConnectionState, DeviceManager, FakeFinder, FakeKeyboard, FaultPlan, HardwareError,
                          WriteOutcome)
from src.hardware.auth import Permission
from src.hardware.fake import FakeDevice, SimTransport
from src.hardware.interfaces import DeviceFinder
from src.hardware.urx75 import URX75_INFO, Urx75Device
from src.hid_device import ReplyTimeout, TransportError, TransportIOError

S = ConnectionState
NEW = {0: (1, 2, 3), 45: (4, 5, 6), 46: (7, 8, 9)}
FRAME = Frame.black(128).with_colors(NEW)
UNEXPECTED = [TransportError("raw hid transport failure"), OSError("raw os error"), RuntimeError("something else entirely"),
              TransportIOError("typed io error that nobody translated"), ReplyTimeout("typed timeout that nobody translated")]
IDS = ["TransportError", "OSError", "RuntimeError", "TransportIOError", "ReplyTimeout"]


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class ScriptedDevice(FakeDevice):
    """Buffer-level device that raises a chosen exception on the n-th read_state / write_rgb / close, and counts everything."""

    def __init__(self, kb, owner, info):
        super().__init__(kb, FaultPlan(), info)
        self.owner = owner
        self.close_calls = 0

    def read_state(self):
        n = self.owner.counts["read_state"] = self.owner.counts.get("read_state", 0) + 1
        self.owner.raise_if("read_state", n)
        return super().read_state()

    def write_rgb(self, rgb):
        n = self.owner.counts["write_rgb"] = self.owner.counts.get("write_rgb", 0) + 1
        self.owner.raise_if("write_rgb", n)
        return super().write_rgb(rgb)

    def close(self):
        self.close_calls += 1
        self.owner.close_total += 1
        self.owner.raise_if("close", self.owner.close_total)
        super().close()


class ScriptedFinder(FakeFinder):
    def __init__(self, kb):
        super().__init__(kb)
        self.script = {}                  # {(op, n): exception}
        self.counts = {}
        self.close_total = 0
        self.open_exc = None

    def at(self, op, n, exc):
        self.script[(op, n)] = exc
        return self

    def raise_if(self, op, n):
        exc = self.script.get((op, n))
        if exc is not None:
            raise exc

    def open(self, info, *, budget):
        self.open_calls += 1
        self.budgets.append(budget)
        if self.open_exc is not None:
            raise self.open_exc
        d = ScriptedDevice(self.keyboard, self, info)
        self.devices.append(d)
        return d


class Rig:
    def __init__(self, finder=None, backup_sink=None):
        self.kb = FakeKeyboard()
        self.finder = finder or ScriptedFinder(self.kb)
        self.kb = self.finder.keyboard
        self.clock = Clock()
        self.auth = Authorizer(self.clock)
        self.mgr = DeviceManager(self.finder, self.auth, backup_sink=backup_sink or (lambda snap: "backup"))

    def rg(self):
        return self.auth.grant_read("READ 744db02f")

    def wg(self, plan):
        return self.auth.grant_write(f"SEND {plan.digest}", plan.target_rgb)

    def ex(self, plan, wg=None):
        wg = wg or self.wg(plan)
        return self.mgr.execute_apply(plan, wg, fresh_read_grant=self.rg(), verify_read_grant=self.rg())

    def plan(self):
        self.mgr.detect()
        return self.mgr.prepare_apply(FRAME, self.rg())

    def synced(self):
        self.mgr.detect()
        self.mgr.read_state(self.rg())
        assert self.mgr.state is S.SYNCED and self.mgr.snapshot is not None

    def closed_all(self):
        return all(d.close_calls == 1 for d in self.finder.devices) and self.mgr._device is None


def assert_failed_safe(r, state=S.UNKNOWN):
    m = r.mgr
    assert m.state is state and m.state is not S.SYNCED
    assert m.snapshot is None and m.verified_rgb is None and m._plan is None
    assert r.auth.outstanding == 0                                 # every outstanding grant is revoked
    assert m._device is None                                       # no session is held after the operation
    assert not [t for t in m.transitions if t[1] is S.DISCONNECTED]   # an unexpected error is never read as a confirmed disconnect


# ================================================================== A. device read
@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_during_read_leaves_unknown_not_synced_and_propagates_the_original(exc):
    r = Rig()
    r.synced()                                                       # a trustworthy old snapshot exists ...
    spare = r.rg()                                                   # ... and a grant is outstanding
    r.finder.at("read_state", 2, exc)
    g = r.rg()
    with pytest.raises(type(exc)) as ei:
        r.mgr.read_state(g)
    assert ei.value is exc                                           # the ORIGINAL exception object, unchanged
    assert_failed_safe(r)
    assert r.finder.open_calls == 2 and r.closed_all()
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(g)                                          # the consumed grant cannot be reused
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(spare)                                      # the spare grant was revoked by the fault
    assert r.finder.open_calls == 2                                  # and neither attempt reached the device


def test_unexpected_read_failure_is_not_a_disconnect_and_next_read_needs_new_grant_and_new_session():
    r = Rig()
    r.synced()
    r.finder.at("read_state", 2, OSError("boom"))
    with pytest.raises(OSError):
        r.mgr.read_state(r.rg())
    assert r.mgr.state is S.UNKNOWN
    snap = r.mgr.read_state(r.rg())                                  # a fresh authorized read is allowed from UNKNOWN ...
    assert r.mgr.state is S.SYNCED and r.mgr.snapshot is snap
    assert r.finder.open_calls == 3 and len(r.finder.devices) == 3   # ... in a brand-new session
    assert [d.close_calls for d in r.finder.devices] == [1, 1, 1]


# ================================================================== B. review
@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_during_review_leaves_no_usable_plan(exc):
    r = Rig()
    old = r.plan()                                                   # an earlier, valid plan
    assert r.mgr._plan is old
    r.finder.at("read_state", 2, exc)
    with pytest.raises(type(exc)):
        r.mgr.prepare_apply(FRAME, r.rg())
    assert_failed_safe(r)
    writes = r.kb.write_attempts
    with pytest.raises(HardwareError, match="stale or not current"):
        r.ex(old)                                                    # the old plan cannot be executed (and consumes nothing on the device)
    assert r.kb.write_attempts == writes == 0


def test_review_interrupted_after_the_read_leaves_no_plan_and_propagates_unchanged():
    def sink(snap):
        raise KeyboardInterrupt()
    r = Rig(backup_sink=sink)
    r.mgr.detect()
    with pytest.raises(KeyboardInterrupt):
        r.mgr.prepare_apply(FRAME, r.rg())
    assert r.mgr._plan is None and r.kb.write_attempts == 0 and r.finder.devices[0].close_calls == 1


def test_review_unexpected_backup_failure_is_refused_without_a_plan():
    def sink(snap):
        raise OSError("disk full")
    r = Rig(backup_sink=sink)
    r.mgr.detect()
    with pytest.raises(HardwareError, match="backup failed"):
        r.mgr.prepare_apply(FRAME, r.rg())
    assert r.mgr._plan is None and r.kb.write_attempts == 0


# ================================================================== C. apply: freshness read
@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_in_the_freshness_read_is_not_sent_and_unknown(exc):
    r = Rig()
    plan = r.plan()
    r.finder.at("read_state", 2, exc)                                # read #1 was the review, #2 is the apply's freshness read
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.NOT_SENT and not res.acknowledged and not res.verified and not res.budget_refused and not res.stale
    assert "freshness" in res.message or "pre-write read failed" in res.message
    assert_failed_safe(r)
    assert r.kb.write_attempts == 0 and r.finder.counts.get("write_rgb", 0) == 0     # no write was even attempted
    assert r.closed_all() and len(r.finder.devices) == 2
    assert plan.stale is False                                       # not a stale plan: it is simply unusable (state is no longer SYNCED)
    with pytest.raises(HardwareError, match="stale or not current"):
        r.ex(plan)


# ================================================================== D. write phase
def packet_rig(raise_at, exc, nth, plan_faults=None):
    """Real Urx75Device over a real SimTransport; `exchange` raises `exc` on the `nth` exchange of command `raise_at` (e.g. 'AA23')."""
    kb = FakeKeyboard()
    plan = plan_faults or FaultPlan()

    class PacketFinder(DeviceFinder):
        def __init__(self):
            self.transports, self.open_calls = [], 0

        def find(self):
            return [URX75_INFO]

        def open(self, info, *, budget):
            self.open_calls += 1
            tp = SimTransport(kb, plan, budget)
            orig, seen = tp.exchange, {"n": 0}

            def exchange(pkt):
                if f"AA{pkt[1]:02X}" == raise_at:
                    seen["n"] += 1
                    if seen["n"] == nth and len(self.transports) == 2:      # only inside the apply session (the 2nd session)
                        raise exc
                return orig(pkt)
            tp.exchange = exchange
            self.transports.append(tp)
            return Urx75Device(tp, info)

    f = PacketFinder()
    r = Rig.__new__(Rig)
    r.kb, r.finder, r.clock = kb, f, Clock()
    r.auth = Authorizer(r.clock)
    r.mgr = DeviceManager(f, r.auth, backup_sink=lambda s: "backup")
    return r


def aa(kb, cmd):
    return kb.ops.count(f"AA {cmd:02X}")


@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_before_the_first_aa23_is_aborted_unknown_and_no_aa23_is_sent(exc):
    r = packet_rig("AA10", exc, nth=2)                               # apply session: AA10 #1 = freshness read, AA10 #2 = the write group's header
    r.mgr.detect()
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.ABORTED and not res.acknowledged and not res.verified
    assert_failed_safe(r)
    assert aa(r.kb, 0x23) == 0 and r.kb.write_attempts == 0           # no AA 23 was sent ...
    assert r.kb.rgb_bytes != plan.target_rgb                          # ... so the keyboard still holds the old colours
    assert r.finder.transports[1].closed and len(r.finder.transports) == 2

@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_after_the_first_aa23_keeps_partial_write_handling(exc):
    r = packet_rig("AA23", exc, nth=3)                               # the third AA 23 of the apply session
    r.mgr.detect()
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.ABORTED and not res.acknowledged and not res.verified
    assert "PARTIAL STATE POSSIBLE" in res.message
    assert_failed_safe(r)
    assert aa(r.kb, 0x23) == 2                                       # two chunks reached the keyboard, the third raised before sending
    assert r.finder.transports[1].closed
    assert aa(r.kb, 0x22) == 14 and aa(r.kb, 0x11) == 2              # review read + freshness read only: no verifying read, no resend, no AA11 commit


def test_exception_during_the_closing_aa11_is_partial_write_handling():
    r = packet_rig("AA11", OSError("link died on the closing AA 11"), nth=2)      # AA11 #1 = freshness read, #2 = the write's closing AA11
    r.mgr.detect()
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.ABORTED and "PARTIAL STATE POSSIBLE" in res.message
    assert_failed_safe(r)
    assert aa(r.kb, 0x23) == 7                                       # all seven chunks were sent: the write is NOT claimed to be complete or verified
    assert not res.verified and aa(r.kb, 0x22) == 14


def test_unexpected_exception_straight_out_of_write_rgb_is_conservative_partial():
    for exc in (RuntimeError("adapter bug"), OSError("raw")):
        r = Rig()
        plan = r.plan()
        r.finder.at("write_rgb", 1, exc)
        res = r.ex(plan)
        assert res.outcome is WriteOutcome.ABORTED and "PARTIAL STATE POSSIBLE" in res.message and not res.verified
        assert_failed_safe(r)
        assert r.finder.counts["write_rgb"] == 1 and r.closed_all()    # exactly one write call: never retried


# ================================================================== E. verification read
@pytest.mark.parametrize("exc", UNEXPECTED, ids=IDS)
def test_unexpected_exception_in_the_verification_read_is_acknowledged_unverified_and_unknown(exc):
    r = Rig()
    plan = r.plan()
    r.finder.at("read_state", 3, exc)                                # review, freshness, VERIFYING read
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.ACKNOWLEDGED_UNVERIFIED and res.acknowledged and not res.verified
    assert_failed_safe(r)                                            # verified_rgb is None, snapshot is None
    assert r.kb.write_attempts == 1 and r.finder.counts["write_rgb"] == 1 and r.closed_all()


# ================================================================== F. session opening and closing
def test_unexpected_exception_while_opening_the_session_for_a_read():
    r = Rig()
    r.synced()
    r.finder.open_exc = OSError("cannot open")
    with pytest.raises(OSError):
        r.mgr.read_state(r.rg())
    assert_failed_safe(r)


def test_unexpected_exception_while_opening_the_apply_session_is_not_sent():
    r = Rig()
    plan = r.plan()
    r.finder.open_exc = TransportError("cannot open")
    res = r.ex(plan)
    assert res.outcome is WriteOutcome.NOT_SENT and not res.acknowledged
    assert_failed_safe(r)
    assert r.kb.write_attempts == 0 and r.finder.counts.get("write_rgb", 0) == 0
    r.finder.open_exc = None
    with pytest.raises(HardwareError, match="stale or not current"):
        r.ex(plan)


def test_a_failing_close_never_masks_the_operations_own_failure():
    r = Rig()
    r.synced()
    r.finder.at("read_state", 2, RuntimeError("read blew up")).at("close", 2, OSError("close blew up too"))
    with pytest.raises(RuntimeError, match="read blew up"):          # the ORIGINAL failure propagates, not the close error
        r.mgr.read_state(r.rg())
    assert_failed_safe(r)
    assert r.finder.devices[1].close_calls == 1                      # close was attempted once, never retried
    assert len(r.mgr.close_failures) == 1 and r.mgr.close_failures[0][0] == "OSError"


def test_a_failing_close_after_a_verified_apply_is_recorded_and_does_not_rewrite_the_verified_result():
    """DECISION (reported at the review gate): a close() failure does not change what the verifying read PROVED about the RGB buffer, so
    VERIFIED / SYNCED stands; the failure is recorded in `close_failures`, the session is never reused and the next operation opens a new one."""
    r = Rig()
    plan = r.plan()
    r.finder.at("close", 2, OSError("close failed"))                 # close #1 = the review session, #2 = the apply session
    res = r.ex(plan)
    # 1. the result stands: a successful verification is NOT downgraded by a later cleanup failure
    assert res.outcome is WriteOutcome.VERIFIED and res.verified and res.acknowledged and r.mgr.state is S.SYNCED
    assert r.mgr.verified_rgb == plan.target_rgb and r.mgr.snapshot is not None and r.kb.rgb_bytes == plan.target_rgb
    # 2. the close failure is RECORDED (type and text), not silent
    assert r.mgr.close_failures == [("OSError", "close failed")]
    # 3. no retry: the failing close was attempted exactly once; no write or read was repeated
    apply_dev = r.finder.devices[1]
    assert apply_dev.close_calls == 1 and r.finder.close_total == 2
    assert r.finder.counts == {"read_state": 3, "write_rgb": 1}      # review, freshness, verify reads and ONE write: nothing repeated
    assert r.kb.write_attempts == 1
    # 4. no session reuse: the manager holds nothing, and the dead session is never used again
    assert r.mgr._device is None
    opens = r.finder.open_calls
    # 5. the next operation needs fresh authorization and creates a FRESH session
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(object())                                   # no valid grant, no session
    assert r.finder.open_calls == opens                              # a refused attempt opens nothing
    r.mgr.read_state(r.rg())
    assert len(r.finder.devices) == 3 and r.finder.devices[2] is not apply_dev and r.finder.open_calls == opens + 1
    assert apply_dev.close_calls == 1                                # the failed-to-close session was never touched again
    assert r.mgr.close_failures == [("OSError", "close failed")]     # and nothing new was recorded


# ================================================================== G. BaseException (never swallowed, never translated)
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(3), GeneratorExit()], ids=["KeyboardInterrupt", "SystemExit", "GeneratorExit"])
def test_base_exception_during_read_protects_state_and_propagates_the_identical_object(exc):
    r = Rig()
    r.synced()
    spare = r.rg()
    r.finder.at("read_state", 2, exc)
    with pytest.raises(type(exc)) as ei:
        r.mgr.read_state(r.rg())
    assert ei.value is exc
    assert_failed_safe(r) and r.closed_all()
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(spare)


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(3)], ids=["KeyboardInterrupt", "SystemExit"])
@pytest.mark.parametrize("where,n", [("read_state", 2), ("write_rgb", 1), ("read_state", 3)], ids=["freshness", "write", "verify"])
def test_base_exception_during_apply_protects_state_and_propagates_the_identical_object(exc, where, n):
    r = Rig()
    plan = r.plan()
    r.finder.at(where, n, exc)
    with pytest.raises(type(exc)) as ei:
        r.ex(plan)
    assert ei.value is exc
    assert_failed_safe(r) and r.closed_all()
    calls = 0 if (where == "read_state" and n == 2) else 1                 # write_rgb calls reaching the device (the scripted device raises first)
    assert r.finder.counts.get("write_rgb", 0) == calls
    with pytest.raises(HardwareError, match="stale or not current"):
        r.ex(plan)                                                   # the plan is dead
    assert r.finder.counts.get("write_rgb", 0) == calls and r.kb.write_attempts == (1 if where == "read_state" and n == 3 else 0)


def test_base_exception_while_opening_a_session_protects_state():
    r = Rig()
    r.synced()
    r.finder.open_exc = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        r.mgr.read_state(r.rg())
    assert_failed_safe(r)
    plan_rig = Rig()
    plan = plan_rig.plan()
    plan_rig.finder.open_exc = SystemExit(1)
    with pytest.raises(SystemExit):
        plan_rig.ex(plan)
    assert_failed_safe(plan_rig) and plan_rig.kb.write_attempts == 0


def test_keyboard_interrupt_inside_close_after_a_good_read_still_protects_state():
    r = Rig()
    r.synced()
    r.finder.at("close", 2, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        r.mgr.read_state(r.rg())
    assert_failed_safe(r)


def _into_state(r, state):
    """Drive a fresh Rig into `state` using only ordinary, legal operations."""
    if state is S.IDLE:
        return
    if state is S.ABSENT:
        r.finder.present = False
        r.mgr.detect()
        r.finder.present = True
    elif state is S.DETECTED:
        r.mgr.detect()
    elif state is S.SYNCED:
        r.synced()
    elif state is S.UNKNOWN:
        r.mgr.detect()
        r.finder.at("read_state", 1, OSError("setup fault"))
        with pytest.raises(OSError):
            r.mgr.read_state(r.rg())
    elif state is S.DISCONNECTED:
        r.mgr.detect()
        r.mgr.disconnect()
    assert r.mgr.state is state


class BoomFinder(ScriptedFinder):
    def __init__(self, kb, exc):
        super().__init__(kb)
        self.exc, self.find_calls_made = exc, 0

    def find(self):
        self.find_calls_made += 1
        raise self.exc


@pytest.mark.parametrize("exc", [OSError("enumeration blew up"), TransportError("raw transport"), RuntimeError("bug"),
                                 KeyboardInterrupt(), SystemExit(2)], ids=["OSError", "TransportError", "RuntimeError", "KeyboardInterrupt", "SystemExit"])
@pytest.mark.parametrize("start", [S.DETECTED, S.SYNCED, S.UNKNOWN], ids=["from-DETECTED", "from-SYNCED", "from-UNKNOWN"])
def test_unexpected_detect_failure_falls_to_unknown_never_absent_never_synced(start, exc):
    r = Rig()
    _into_state(r, start)
    spare = r.rg()                                                   # an outstanding grant
    r.mgr._finder = BoomFinder(r.kb, exc)
    with pytest.raises(type(exc)) as ei:
        r.mgr.detect()
    assert ei.value is exc                                           # the ORIGINAL exception object, unchanged
    m = r.mgr
    assert m.state is S.UNKNOWN                                      # not ABSENT (no evidence of absence), not DISCONNECTED, not SYNCED
    assert m.info is None and m.snapshot is None and m.verified_rgb is None and m._plan is None and m._device is None
    assert r.auth.outstanding == 0
    with pytest.raises(AuthorizationError, match="unknown, already used or revoked"):
        r.auth.consume(spare, Permission.READ)                       # the outstanding grant was revoked
    assert not [t for t in m.transitions if t[1] in (S.ABSENT, S.DISCONNECTED) and t[2] == "detection failed unexpectedly"]
    assert m.transitions[-1][1] is S.UNKNOWN and m.transitions[-1][0] is start
    with pytest.raises(HardwareError, match="no detected device"):
        m.read_state(r.rg())                                         # reading needs a fresh, successful detect() first


@pytest.mark.parametrize("start", [S.IDLE, S.ABSENT, S.DISCONNECTED], ids=["from-IDLE", "from-ABSENT", "from-DISCONNECTED"])
def test_unexpected_detect_failure_from_states_without_an_unknown_edge_leaves_the_state_unclaimed(start):
    """IDLE / ABSENT / DISCONNECTED have no transition to UNKNOWN (the table is NOT widened). The state is left as it was: the manager makes no
    new claim (in particular it does not say ABSENT or DISCONNECTED on the strength of an exception), and nothing is usable."""
    r = Rig()
    _into_state(r, start)
    before = list(r.mgr.transitions)
    r.mgr._finder = BoomFinder(r.kb, OSError("enumeration blew up"))
    with pytest.raises(OSError):
        r.mgr.detect()
    m = r.mgr
    assert m.state is start and m.transitions == before             # no transition at all was recorded
    assert m.info is None and m.snapshot is None and m.verified_rgb is None and r.auth.outstanding == 0
    with pytest.raises(HardwareError, match="no detected device"):
        m.read_state(r.rg())


def test_a_healthy_detect_after_an_unexpected_detect_failure_recovers_only_through_detected():
    r = Rig()
    r.synced()
    good = r.mgr._finder
    r.mgr._finder = BoomFinder(r.kb, OSError("x"))
    with pytest.raises(OSError):
        r.mgr.detect()
    assert r.mgr.state is S.UNKNOWN
    r.mgr._finder = good
    assert r.mgr.detect() is S.DETECTED and r.mgr.snapshot is None   # never straight back to SYNCED; a fresh authorized read is still required


# ================================================================== 12-14. no reuse; fresh session and fresh authorization are required
def test_after_a_failure_nothing_is_sent_without_new_authorization_and_a_new_apply_needs_a_new_review():
    r = Rig()
    plan = r.plan()
    r.finder.at("read_state", 3, OSError("verify blew up"))
    r.ex(plan)
    ops, opens = len(r.kb.ops), r.finder.open_calls
    with pytest.raises(HardwareError):
        r.ex(plan)                                                   # same plan, fresh grants: still refused (plan consumed, state UNKNOWN)
    assert len(r.kb.ops) == ops and r.finder.open_calls == opens     # no packet, no session
    r.mgr.read_state(r.rg())                                         # a new authorized read ...
    plan2 = r.mgr.prepare_apply(FRAME.with_colors({0: (9, 9, 9)}), r.rg())     # ... and a new review are needed
    assert plan2 is not plan and r.finder.open_calls == opens + 2
    res = r.ex(plan2)
    assert res.outcome is WriteOutcome.VERIFIED
    assert [d.close_calls for d in r.finder.devices] == [1] * len(r.finder.devices)
