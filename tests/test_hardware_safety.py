"""Hardware safety requirements added after the H0/H1 review: stale apply-plan protection and READ authorization at the manager
boundary. Offline only: simulated device, no HID, no packets."""
import ast
from pathlib import Path

import pytest

from src.hardware import (AuthorizationError, Authorizer, ConnectionState, DeviceManager, FakeDevice, FakeKeyboard, FaultKind, FaultPlan,
                          HardwareError, WriteOutcome)
from tests.test_hardware_h1 import FRAME, Rig, dev

ROOT = Path(__file__).resolve().parent.parent
S = ConnectionState


def reads(r):
    return r.kb.ops.count("read")


# ================================================================== 1. stale apply-plan protection
def test_unchanged_device_state_allows_execution():
    r = Rig()
    plan = r.plan_for()
    res = r.ex(plan, r.wg(plan))
    assert res.verified and not res.stale and not plan.stale and r.kb.write_attempts == 1
    assert reads(r) == 3                                              # prepare read + freshness read + verifying read
    assert plan.base_sha256 == plan.base.rgb_sha256


def test_changed_mapped_led_rejects_execution_without_any_write():
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[135:138] = bytes((0xAA, 0xBB, 0xCC))                    # an onboard edit of A after the plan was made
    changed = r.kb.rgb_bytes
    res = r.ex(plan, r.wg(plan))
    assert res.stale and res.outcome is WriteOutcome.NOT_SENT and not res.acknowledged and not res.verified
    assert plan.stale and res.mismatched_offsets == (135, 136, 137)
    assert "write" not in r.kb.ops and r.kb.write_attempts == 0 and r.kb.chunks_applied == 0
    assert r.kb.rgb_bytes == changed                                  # the newer state was not touched


def test_changed_unmapped_led_rejects_execution_and_is_never_overwritten():
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[300] ^= 0xFF                                             # LED 100 has no mapping: the plan preserves its OLD value
    changed = r.kb.rgb_bytes
    assert plan.target_rgb[300] != changed[300]                       # executing would have overwritten the newer value
    res = r.ex(plan, r.wg(plan))
    assert res.stale and res.mismatched_offsets == (300,)
    assert r.kb.write_attempts == 0 and r.kb.rgb_bytes == changed and r.mgr.state is S.SYNCED
    assert r.mgr.snapshot.rgb == changed                              # the authorized fresh read is the current knowledge


@pytest.mark.parametrize("offset", [0, 1, 2, 90, 135, 138, 140, 141, 300, 383])
def test_any_changed_byte_never_causes_a_write(offset):
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[offset] ^= 0x01
    res = r.ex(plan, r.wg(plan))
    assert res.stale and r.kb.write_attempts == 0 and "write" not in r.kb.ops


def test_changed_settings_block_also_rejects_execution():
    r = Rig()
    plan = r.plan_for()
    r.kb.settings[7] = 9
    res = r.ex(plan, r.wg(plan))
    assert res.stale and r.kb.write_attempts == 0 and res.mismatched_offsets == ()


def test_stale_plan_cannot_be_reused_and_is_not_regenerated_or_retried():
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[300] ^= 0x10
    assert r.ex(plan, r.wg(plan)).stale
    ops_after = list(r.kb.ops)
    assert ops_after == ["read", "read"]                              # prepare read + one freshness read, nothing else
    assert r.mgr._plan is None and r.auth.outstanding == 0            # no silent regeneration; leftover grants revoked
    with pytest.raises(HardwareError, match="stale"):
        r.ex(plan, r.wg(plan))                                        # even with fresh, valid grants
    assert r.kb.ops == ops_after and r.kb.write_attempts == 0


def test_old_plan_is_refused_once_a_new_plan_is_prepared():
    r = Rig()
    old = r.plan_for()
    new = r.mgr.prepare_apply(FRAME, r.rg())
    with pytest.raises(HardwareError, match="stale"):
        r.ex(old, r.wg(old))
    assert r.kb.write_attempts == 0
    assert r.ex(new, r.wg(new)).verified and r.kb.write_attempts == 1


def test_a_new_plan_after_a_stale_one_is_built_from_the_changed_state_and_preserves_it():
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[300] = 0x5A
    assert r.ex(plan, r.wg(plan)).stale
    new = r.mgr.prepare_apply(FRAME, r.rg())                          # an explicit new prepare = an explicit new fresh read
    assert new.base.rgb[300] == 0x5A and new.target_rgb[300] == 0x5A
    assert r.ex(new, r.wg(new)).verified and r.kb.rgb_bytes[300] == 0x5A


def test_stale_rejection_revokes_outstanding_grants():
    r = Rig()
    plan = r.plan_for()
    spare = r.rg()
    r.kb.rgb[10] ^= 1
    assert r.ex(plan, r.wg(plan)).stale
    with pytest.raises(AuthorizationError):
        r.mgr.read_state(spare)


def test_freshness_read_faults_mean_nothing_is_written():
    for kind, state in ((FaultKind.TIMEOUT, S.UNKNOWN), (FaultKind.DISCONNECT, S.DISCONNECTED), (FaultKind.BAD_ACK, S.UNKNOWN)):
        r = Rig(FaultPlan().add(kind, "read_state", nth=2))
        plan = r.plan_for()
        res = r.ex(plan, r.wg(plan))
        assert res.outcome is WriteOutcome.NOT_SENT and not res.stale and r.mgr.state is state
        assert r.kb.write_attempts == 0 and "write" not in r.kb.ops


def test_a_change_that_is_reverted_before_execution_is_not_stale():
    r = Rig()
    plan = r.plan_for()
    r.kb.rgb[300] ^= 1
    r.kb.rgb[300] ^= 1                                                # the same bytes again: the SHA-256 matches
    assert r.ex(plan, r.wg(plan)).verified


def test_fake_snapshots_expose_changes_deterministically():
    kb, d = dev()
    before = d.read_state()
    kb.rgb[200] ^= 0x01
    after = d.read_state()
    assert before.rgb_sha256 != after.rgb_sha256 and d.read_state().rgb_sha256 == after.rgb_sha256


# ================================================================== 2. READ authorization at the manager boundary
class SpyAuthorizer(Authorizer):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.read_consumes = 0

    def consume(self, grant, permission, **kw):
        super().consume(grant, permission, **kw)
        if permission.value == "read":
            self.read_consumes += 1


def spy_rig(plan=None):
    r = Rig(plan)
    r.auth = SpyAuthorizer(r.clock)
    r.mgr = DeviceManager(r.finder, r.auth, backup_sink=r._sink)
    return r


def test_every_device_read_is_matched_by_exactly_one_consumed_read_grant():
    r = spy_rig()
    assert reads(r) == r.auth.read_consumes == 0
    r.mgr.detect()
    assert reads(r) == r.auth.read_consumes == 0
    r.mgr.read_state(r.rg())
    assert reads(r) == r.auth.read_consumes == 1
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    assert reads(r) == r.auth.read_consumes == 2
    assert r.ex(plan, r.wg(plan)).verified
    assert reads(r) == r.auth.read_consumes == 4                      # + freshness read + verifying read


def test_read_counts_match_grants_even_when_faults_occur():
    for fp in (FaultPlan().add(FaultKind.TIMEOUT, "read_state", nth=2), FaultPlan().add(FaultKind.DISCONNECT, "read_state", nth=3),
               FaultPlan().add(FaultKind.TIMEOUT, "write_rgb")):
        r = spy_rig(fp)
        r.mgr.detect()
        try:
            p = r.mgr.prepare_apply(FRAME, r.rg())
            r.ex(p, r.wg(p))
        except HardwareError:
            pass
        assert reads(r) <= r.auth.read_consumes                      # a read never happens without a grant (an unused grant may be burned)


def test_no_read_grant_means_no_read_packets():
    r = Rig()
    r.mgr.detect()
    for bad in (None, "READ 744db02f", 0, object()):
        with pytest.raises(AuthorizationError):
            r.mgr.read_state(bad)
        with pytest.raises(AuthorizationError):
            r.mgr.prepare_apply(FRAME, bad)
    assert reads(r) == 0 and not r.kb.touched
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    n = len(r.kb.ops)
    for fr, vr in ((None, True), (True, None), ("x", True), (True, "x")):
        with pytest.raises(AuthorizationError):
            r.ex(plan, r.wg(plan), fresh=fr, verify=vr)
        assert len(r.kb.ops) == n                                     # no device contact at all
    assert r.kb.write_attempts == 0


def test_execute_apply_cannot_be_called_without_its_read_grants():
    r = Rig()
    plan = r.plan_for()
    with pytest.raises(TypeError):
        r.mgr.execute_apply(plan, r.wg(plan))
    assert r.kb.write_attempts == 0


def test_a_valid_read_grant_allows_exactly_one_read():
    r = Rig()
    r.mgr.detect()
    g = r.rg()
    r.mgr.read_state(g)
    assert reads(r) == 1
    for _ in range(2):
        with pytest.raises(AuthorizationError):
            r.mgr.read_state(g)
    assert reads(r) == 1


def test_a_read_grant_cannot_authorize_a_write_and_a_write_grant_cannot_authorize_a_read():
    r = Rig()
    plan = r.plan_for()
    n = len(r.kb.ops)
    with pytest.raises(AuthorizationError, match="not write"):
        r.ex(plan, r.rg())                                            # a READ grant offered as the WRITE grant
    assert r.kb.write_attempts == 0 and len(r.kb.ops) == n
    r = Rig()
    plan = r.plan_for()
    n = len(r.kb.ops)
    with pytest.raises(AuthorizationError, match="not read"):
        r.mgr.read_state(r.wg(plan))                                  # a WRITE grant offered as a READ grant
    with pytest.raises(AuthorizationError, match="not read"):
        r.ex(plan, r.wg(plan), fresh=r.wg(plan))
    with pytest.raises(AuthorizationError, match="not read"):
        r.ex(plan, r.wg(plan), verify=r.wg(plan))
    assert len(r.kb.ops) == n and r.kb.write_attempts == 0


def test_expired_and_reused_read_grants_are_rejected_for_every_read():
    r = Rig()
    r.mgr.detect()
    g = r.rg()
    r.clock.t += 121
    with pytest.raises(AuthorizationError, match="expired"):
        r.mgr.read_state(g)
    assert reads(r) == 0
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    old_read = r.rg()
    r.clock.t += 121
    with pytest.raises(AuthorizationError, match="expired"):
        r.ex(plan, r.wg(plan), fresh=old_read)
    r = Rig()
    r.mgr.detect()
    used = r.rg()
    r.mgr.read_state(used)
    plan = r.mgr.prepare_apply(FRAME, r.rg())
    with pytest.raises(AuthorizationError, match="already used"):
        r.ex(plan, r.wg(plan), fresh=used)
    assert r.kb.write_attempts == 0


def test_the_same_read_grant_cannot_serve_both_execute_reads():
    r = Rig()
    plan = r.plan_for()
    g = r.rg()
    n = len(r.kb.ops)
    with pytest.raises(AuthorizationError, match="already used"):
        r.ex(plan, r.wg(plan), fresh=g, verify=g)
    assert len(r.kb.ops) == n and r.kb.write_attempts == 0


def test_construction_and_passive_detection_perform_no_reads():
    r = spy_rig()
    assert reads(r) == 0 and r.auth.read_consumes == 0 and not r.kb.touched
    r.mgr.detect()
    r.mgr.detect()
    assert reads(r) == 0 and r.kb.reads == 0 and not r.kb.touched and r.finder.open_calls == 0


def test_manager_source_has_one_read_authorization_per_device_read():
    """Static guard: in manager.py every function that calls `<device>.read_state()` consumes at least as many READ grants.
    H4.1: the body of the apply lives in the private helper `_apply_in_session`; its device reads are counted for `execute_apply` (the
    only function allowed to call it, checked below), which is where the READ grants are consumed, before any device contact."""
    tree = ast.parse((ROOT / "src" / "hardware" / "manager.py").read_text(encoding="utf-8"))
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}

    def device_reads(fn):
        return [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "read_state" and not (isinstance(n.func.value, ast.Name) and n.func.value.id == "self")]

    callers = [f.name for f in fns.values() for n in ast.walk(f)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_apply_in_session"]
    assert callers == ["execute_apply"]                               # the helper that reads twice is reachable from the grant-checked entry only
    checked = 0
    for name, fn in fns.items():
        if name == "_apply_in_session":
            continue
        reads = device_reads(fn) + (device_reads(fns["_apply_in_session"]) if name == "execute_apply" else [])
        consumes = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "consume"
                    and any(isinstance(a, ast.Attribute) and a.attr == "READ" for a in n.args)]
        if reads:
            checked += 1
            assert len(consumes) >= len(reads), name
    assert checked == 2                                               # read_state and execute_apply: the only entries that read the device
    assert len(device_reads(fns["_apply_in_session"])) == 2          # freshness read + verifying read: exactly the two READ grants
