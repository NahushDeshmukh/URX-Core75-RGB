"""H4.1: per-operation sessions with exact packet budgets, and the pre-flight budget gate, at the GENERIC manager boundary.

These tests use only buffer-level fakes (no URX protocol, no transport): the manager must size and gate its sessions from what the device
DECLARES (`DeviceInfo.packets_per_read/write`) and REPORTS (`KeyboardDevice.packets_remaining`), without any knowledge of a transport.
Simulation only: no HID, no enumeration, no packets."""
import ast
from pathlib import Path

import pytest

from src.engine import Frame
from src.hardware import (AuthorizationError, Authorizer, ConnectionState, DeviceInfo, DeviceManager, FakeDevice, FakeFinder, FakeKeyboard,
                          FaultKind, FaultPlan, HardwareError, InsufficientPacketBudget, KeyboardDevice, TransportDisconnected, WriteOutcome,
                          default_rgb)

ROOT = Path(__file__).resolve().parent.parent
S = ConnectionState
NEW = {0: (1, 2, 3), 45: (4, 5, 6), 46: (7, 8, 9)}           # Esc, A, S
FRAME = Frame.black(128).with_colors(NEW)
COSTS = DeviceInfo("urx_core75_se", 0x36B0, 0x3021, "fake with declared packet costs", packets_per_read=11, packets_per_write=11)


class BudgetedDevice(FakeDevice):
    """A buffer-level device that does its own packet accounting: every read costs 11, every write 11 (like the URX adapter)."""

    def __init__(self, keyboard, plan, info, budget, log):
        super().__init__(keyboard, plan, info)
        self.left, self.log, self.close_calls = budget, log, 0

    @property
    def packets_remaining(self):
        return self.left

    def read_state(self):
        self.left -= 11
        self.log.append("read")
        return super().read_state()

    def write_rgb(self, rgb):
        if self.left < 11:
            raise InsufficientPacketBudget("adapter: not enough packets left to start a write")
        self.left -= 11
        self.log.append("write")
        return super().write_rgb(rgb)

    def close(self):
        self.close_calls += 1
        super().close()


class BudgetFinder(FakeFinder):
    def __init__(self, kb, plan=None, info=COSTS, grant=None):
        super().__init__(kb, plan, info)
        self.grant, self.log, self.opened = grant, [], []

    def open(self, info, *, budget):
        self.open_calls += 1
        self.budgets.append(budget)
        if not self.keyboard.connected:
            raise TransportDisconnected("no device to open")
        dev = BudgetedDevice(self.keyboard, self.plan, info, budget if self.grant is None else self.grant, self.log)
        self.opened.append(dev)
        return dev


class Rig:
    def __init__(self, finder=None, plan=None):
        self.kb = FakeKeyboard()
        self.finder = finder if finder is not None else BudgetFinder(self.kb, plan)
        self.kb = self.finder.keyboard
        self.auth = Authorizer(lambda: 1000.0)
        self.mgr = DeviceManager(self.finder, self.auth, backup_sink=lambda snap: "backup")

    def rg(self):
        return self.auth.grant_read("READ 744db02f")

    def plan(self, frame=FRAME):
        self.mgr.detect()
        return self.mgr.prepare_apply(frame, self.rg())

    def ex(self, plan):
        wg = self.auth.grant_write(f"SEND {plan.digest}", plan.target_rgb)
        return self.mgr.execute_apply(plan, wg, fresh_read_grant=self.rg(), verify_read_grant=self.rg())


# ================================================================== the declared costs and the budgets derived from them
def test_budgets_derive_from_the_declared_costs_only():
    assert COSTS.read_budget == 11 and COSTS.write_and_verify_packets == 22 and COSTS.apply_budget == 33
    odd = DeviceInfo("urx_core75_se", 1, 2, "", packets_per_read=7, packets_per_write=5)
    assert (odd.read_budget, odd.write_and_verify_packets, odd.apply_budget) == (7, 12, 19)
    for partial in (DeviceInfo("x", 1, 2, "", packets_per_read=11), DeviceInfo("x", 1, 2, "", packets_per_write=11), DeviceInfo("x", 1, 2)):
        assert partial.read_budget is None and partial.write_and_verify_packets is None and partial.apply_budget is None


def test_every_operation_asks_the_finder_for_its_own_exact_budget():
    r = Rig()
    r.mgr.detect()
    r.mgr.read_state(r.rg())
    p = r.mgr.prepare_apply(FRAME, r.rg())
    assert r.finder.budgets == [11, 11]
    assert r.ex(p).verified
    assert r.finder.budgets == [11, 11, 33] and r.finder.open_calls == 3
    r.mgr.read_state(r.rg())
    assert r.finder.budgets == [11, 11, 33, 11]                                  # the budget never accumulates: it depends on the operation only


def test_a_device_without_packet_accounting_gets_no_budget_and_no_gate():
    kb = FakeKeyboard()
    finder = FakeFinder(kb)                                                       # FAKE_URX_INFO declares no costs
    auth = Authorizer(lambda: 1000.0)
    mgr = DeviceManager(finder, auth, backup_sink=lambda s: "b")
    mgr.detect()
    p = mgr.prepare_apply(FRAME, auth.grant_read("READ 744db02f"))
    res = mgr.execute_apply(p, auth.grant_write(f"SEND {p.digest}", p.target_rgb), fresh_read_grant=auth.grant_read("READ 744db02f"),
                            verify_read_grant=auth.grant_read("READ 744db02f"))
    assert finder.budgets == [None, None] and res.verified and not res.budget_refused


# ================================================================== the pre-flight gate
@pytest.mark.parametrize("granted,outcome_ok", [(33, True), (34, True), (40, True), (32, False), (22, False), (12, False), (11, False)])
def test_gate_needs_write_plus_verification_after_the_freshness_read(granted, outcome_ok):
    f = BudgetFinder(FakeKeyboard(), grant=None)
    r = Rig(f)
    p = r.plan()
    f.grant = granted                                                             # what the transport grants the APPLY session
    res = r.ex(p)
    if outcome_ok:
        assert res.verified and not res.budget_refused and f.log[-2:] == ["write", "read"]
    else:
        assert res.outcome is WriteOutcome.NOT_SENT and res.budget_refused and not res.acknowledged and not res.verified
        assert r.kb.write_attempts == 0 and r.kb.chunks_applied == 0 and r.kb.rgb_bytes == default_rgb()
        assert "write" not in f.log                                              # write_rgb was never even called
        assert f.log.count("read") == 2                                          # Review's read + the apply's freshness read, nothing else


def test_gate_refusal_is_synced_not_unknown_and_keeps_the_fresh_snapshot():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    p = r.plan()
    f.grant = 22
    res = r.ex(p)
    assert res.state is S.SYNCED and r.mgr.state is S.SYNCED and r.mgr.state is not S.UNKNOWN
    assert r.mgr.snapshot is not None and r.mgr.snapshot.rgb == default_rgb() and r.mgr.verified_rgb is None
    assert "no AA 23 was sent" in res.message and "22" in res.message and r.mgr.last_error
    assert r.auth.outstanding == 0                                                # grants burned or revoked: nothing can be replayed
    with pytest.raises(HardwareError):                                            # the plan was consumed: no retry with the same plan
        r.ex(p)
    assert f.open_calls == 2 and all(d.close_calls == 1 for d in f.opened)       # no second apply session was opened


def test_gate_fails_closed_when_a_costed_device_cannot_report_its_budget():
    class Silent(BudgetedDevice):
        @property
        def packets_remaining(self):
            return None
    f = BudgetFinder(FakeKeyboard())
    f.open = lambda info, *, budget: f.opened.append(Silent(f.keyboard, f.plan, info, budget, f.log)) or f.opened[-1]
    r = Rig(f)
    p = r.plan()
    res = r.ex(p)
    assert res.budget_refused and res.outcome is WriteOutcome.NOT_SENT and "does not report" in res.message
    assert r.kb.write_attempts == 0 and r.kb.rgb_bytes == default_rgb()


def test_the_adapters_own_refusal_is_treated_like_the_gate_not_like_a_failed_write():
    """Defence in depth: if the manager's gate were bypassed, a device that refuses to START a write (InsufficientPacketBudget) is still NOT_SENT."""
    class LiesAboutBudget(BudgetedDevice):
        @property
        def packets_remaining(self):
            return 1000                                                          # the manager's gate is satisfied ...
    f = BudgetFinder(FakeKeyboard())
    f.open = lambda info, *, budget: f.opened.append(LiesAboutBudget(f.keyboard, f.plan, info, 15 if len(f.opened) else 11, f.log)) or f.opened[-1]
    r = Rig(f)
    p = r.plan()
    res = r.ex(p)                                                                # ... but the device itself has 4 packets left and refuses
    assert res.budget_refused and res.outcome is WriteOutcome.NOT_SENT and res.state is S.SYNCED
    assert r.kb.write_attempts == 0 and r.mgr.snapshot is not None and r.auth.outstanding == 0


def test_gate_runs_after_the_freshness_read_and_after_the_stale_check():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    p = r.plan()
    f.grant = 22
    r.kb.rgb[10] ^= 0xFF                                                          # the keyboard changed since Review
    res = r.ex(p)
    assert res.stale and not res.budget_refused and res.outcome is WriteOutcome.NOT_SENT      # staleness is reported first, as before


def test_gate_refusal_before_aa23_never_touches_a_later_session():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    p = r.plan()
    f.grant = 22
    assert r.ex(p).budget_refused
    f.grant = None
    p2 = r.mgr.prepare_apply(FRAME, r.rg())                                       # a fresh Review opens a fresh, full-budget session
    assert f.budgets[-1] == 11 and r.ex(p2).verified


# ================================================================== session lifecycle
def test_no_session_is_kept_between_operations():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    r.mgr.detect()
    assert r.mgr._device is None and f.open_calls == 0                            # detect opens nothing
    r.mgr.read_state(r.rg())
    assert r.mgr._device is None and f.open_calls == 1 and f.opened[0].close_calls == 1
    p = r.mgr.prepare_apply(FRAME, r.rg())
    assert r.mgr._device is None and f.open_calls == 2
    r.ex(p)
    assert r.mgr._device is None and f.open_calls == 3 and [d.close_calls for d in f.opened] == [1, 1, 1]


@pytest.mark.parametrize("kind", [FaultKind.TIMEOUT, FaultKind.DISCONNECT, FaultKind.BAD_ACK])
def test_a_failed_read_closes_its_session_and_the_next_read_opens_a_new_one(kind):
    f = BudgetFinder(FakeKeyboard(), FaultPlan().add(kind, "read_state", nth=1))
    r = Rig(f)
    r.mgr.detect()
    with pytest.raises(HardwareError):
        r.mgr.read_state(r.rg())
    assert f.opened[0].close_calls == 1 and r.mgr._device is None
    if r.mgr.state is S.DISCONNECTED:
        r.kb.plug()
        r.mgr.detect()
    r.mgr.read_state(r.rg())
    assert f.open_calls == 2 and f.opened[1] is not f.opened[0] and f.opened[0].close_calls == 1 and r.mgr.state is S.SYNCED


@pytest.mark.parametrize("op,nth,kind", [("read_state", 2, FaultKind.TIMEOUT), ("read_state", 2, FaultKind.DISCONNECT),
                                         ("write_rgb", 1, FaultKind.TIMEOUT), ("write_rgb", 1, FaultKind.DISCONNECT),
                                         ("write_rgb", 1, FaultKind.PARTIAL_WRITE), ("write_rgb", 1, FaultKind.BAD_ACK),
                                         ("read_state", 3, FaultKind.TIMEOUT), ("read_state", 3, FaultKind.READBACK_MISMATCH),
                                         ("write_rgb", 1, FaultKind.ACK_WITHOUT_APPLY)])
def test_the_apply_session_is_closed_exactly_once_on_every_failure_path(op, nth, kind):
    f = BudgetFinder(FakeKeyboard(), FaultPlan().add(kind, op, nth=nth, applied=True))
    r = Rig(f)
    p = r.plan()
    r.ex(p)
    apply_dev = f.opened[-1]
    assert apply_dev.close_calls == 1 and r.mgr._device is None and f.open_calls == 2           # one apply session, closed once, never reopened
    # a failed session is not reused: the next authorized read opens another one
    if r.mgr.state is S.DISCONNECTED:
        r.kb.plug()
        r.mgr.detect()
    r.mgr.read_state(r.rg())
    assert f.opened[-1] is not apply_dev and apply_dev.close_calls == 1 and f.open_calls == 3


def test_failing_to_open_the_apply_session_sends_nothing_and_is_not_a_partial_write():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    p = r.plan()
    r.kb.unplug()
    res = r.ex(p)
    assert res.outcome is WriteOutcome.NOT_SENT and r.mgr.state is S.DISCONNECTED and "PARTIAL" not in res.message
    assert f.log.count("write") == 0 and r.kb.write_attempts == 0 and r.mgr._device is None and r.mgr.snapshot is None

    class Broken(BudgetFinder):
        def open(self, info, *, budget):
            self.open_calls += 1
            raise HardwareError("cannot open")
    f2 = Broken(FakeKeyboard())
    r2 = Rig(f2)
    r2.mgr.detect()
    with pytest.raises(HardwareError):
        r2.mgr.read_state(r2.rg())
    assert r2.mgr.state is S.UNKNOWN and r2.mgr._device is None


def test_a_session_cannot_be_opened_twice_at_once():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    r.mgr.detect()
    r.mgr._open_session(11)
    with pytest.raises(HardwareError, match="already open"):
        r.mgr._open_session(11)
    r.mgr._drop_device()
    assert r.mgr._device is None and f.opened[0].close_calls == 1


def test_grants_and_authorization_are_unchanged_by_sessions():
    f = BudgetFinder(FakeKeyboard())
    r = Rig(f)
    r.mgr.detect()
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(None)
    assert f.open_calls == 0                                                      # no grant, no session
    p = r.mgr.prepare_apply(FRAME, r.rg())
    wg = r.auth.grant_write(f"SEND {p.digest}", p.target_rgb)
    with pytest.raises(AuthorizationError):
        r.mgr.execute_apply(p, wg, fresh_read_grant=None, verify_read_grant=r.rg())
    assert f.open_calls == 1                                                      # the failed authorization opened nothing


# ================================================================== the manager stays generic
def test_manager_source_knows_nothing_about_urx_or_transports():
    src = (ROOT / "src" / "hardware" / "manager.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[-1])
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(a.name.split(".")[-1] for a in node.names)
    assert not imported & {"urx75", "fake", "SimTransport", "Urx75Device", "hid", "hid_device", "Mi01Transport", "workflow"}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"max_packets", "SimTransport", "Mi01Transport", "exchange", "sent", "transport"}
    assert "packets_remaining" in names and "write_and_verify_packets" in names and "apply_budget" in names


def test_finder_open_requires_an_explicit_budget_keyword():
    import inspect
    from src.hardware import DeviceFinder, SimUrx75Finder
    for cls in (DeviceFinder, FakeFinder, SimUrx75Finder):
        p = inspect.signature(cls.open).parameters["budget"]
        assert p.kind is inspect.Parameter.KEYWORD_ONLY and p.default is inspect.Parameter.empty, cls
    assert isinstance(KeyboardDevice.packets_remaining, property)


def test_physical_transport_is_still_not_approved():
    from src.hardware import PHYSICAL_TRANSPORT_APPROVED, ALLOWED_TRANSPORT_TYPES, SimTransport
    from src.recovery import LIVE_RECOVERY_APPROVED
    assert PHYSICAL_TRANSPORT_APPROVED is False and ALLOWED_TRANSPORT_TYPES == (SimTransport,) and LIVE_RECOVERY_APPROVED is False
