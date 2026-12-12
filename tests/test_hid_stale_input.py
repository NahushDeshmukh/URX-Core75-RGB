"""H4.2a: `require_clean()` and the stale-input check, fake hid only.

What these tests establish, and what they cannot: `require_clean()` looks for input pending within the bounded drain and refuses the
session if it finds any. It does NOT prove that no late reply can ever arrive. A reply arriving after the drain is caught (when it is
caught) only by response validation and the failure latch; `test_residual_*` documents the cases explicitly."""
import sys

import pytest

from src import hid_device as H
from src import protocol as P
from src.controller import read_state_step, write_rgb_step
from src.hid_device import DrainFailed, Mi01Transport, StaleInputError, TransportIOError, TransportSessionError, UnexpectedReply
from src.rgb_buffer import RgbBuffer
from tests.fakehid import FakeHid


@pytest.fixture(autouse=True)
def no_real_hid(monkeypatch):
    monkeypatch.setitem(sys.modules, "hid", None)


def opened(**kw):
    hid = FakeHid(**kw)
    t = Mi01Transport(hid_module=hid)
    t.open()
    return t, hid, hid.created[0]


# ---------------------------------------------------------------- empty queue
def test_empty_queue_is_clean_with_one_bounded_poll():
    t, _, dev = opened()
    t.require_clean()
    assert dev.read_calls == [(65, H.DRAIN_POLL_MS)] and t.failure is None and dev.written == []     # reads only: nothing is ever sent
    assert t.drain_info["outcome"] == "ok" and t.drain_info["pending"] == 0


# ---------------------------------------------------------------- pending input
def test_pending_stale_report_fails_closed_and_latches():
    t, _, dev = opened()
    dev.preload(1)
    with pytest.raises(StaleInputError, match="already pending") as ei:
        t.require_clean()
    assert ei.value.pending == 1 and t.failure is not None
    with pytest.raises(TransportSessionError):
        t.exchange(P.control_packet(0x10))
    assert dev.written == []                                             # nothing was sent after the refusal


def test_several_pending_reports_are_all_counted():
    t, _, dev = opened()
    dev.preload(5)
    with pytest.raises(StaleInputError) as ei:
        t.require_clean()
    assert ei.value.pending == 5


def test_drain_stale_itself_is_unchanged_it_returns_a_count_and_does_not_latch():
    t, _, dev = opened()
    dev.preload(2)
    assert t.drain_stale() == 2 and t.failure is None
    t.exchange(P.control_packet(0x10))                                   # the stage scripts' contract: count > 0 is THEIR decision


def test_the_check_consumes_the_evidence_a_new_session_then_sees_a_clean_queue():
    hid = FakeHid(backlog=[b"\xaa" + bytes(63)])                         # a stale report waiting for the first handle only
    t1 = Mi01Transport(hid_module=hid)
    t1.open()
    with pytest.raises(StaleInputError):
        t1.require_clean()
    hid.backlog = []                                                     # it was read (and so discarded) by the first handle
    t2 = Mi01Transport(hid_module=hid)
    t2.open()
    t2.require_clean()                                                   # documented behaviour: the condition is not persistent
    assert t2.failure is None


def test_late_reply_from_an_earlier_session_present_at_open_is_rejected():
    hid = FakeHid(no_reply_at=0)
    t1 = Mi01Transport(hid_module=hid)
    t1.open()
    with pytest.raises(H.ReplyTimeout):
        t1.exchange(P.control_packet(0x10))
    t1.close()
    hid.backlog = list(hid.created[0].late)                              # the device answers late; the next handle finds it pending
    hid.faults = {}
    t2 = Mi01Transport(hid_module=hid)
    t2.open()
    with pytest.raises(StaleInputError):
        t2.require_clean()


# ---------------------------------------------------------------- drain failures
def test_endless_reports_raise_drain_failed_within_the_bound_and_latch():
    t, _, dev = opened()
    dev.preload(1000)
    with pytest.raises(DrainFailed, match="keeps sending"):
        t.require_clean()
    assert len(dev.read_calls) == H.DRAIN_MAX_REPORTS + 1 and t.failure is not None


def test_deadline_raises_drain_failed(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(H.time, "monotonic", lambda: now[0])
    t, _, dev = opened()
    dev.preload(1000)
    orig = dev.read
    dev.read = lambda n, timeout_ms=0: (now.__setitem__(0, now[0] + 0.2), orig(n, timeout_ms))[1]
    with pytest.raises(DrainFailed, match="deadline"):
        t.require_clean()
    assert len(dev.read_calls) <= 4 and t.failure is not None


def test_oserror_during_drain_is_typed_recorded_and_latches():
    t, hid, dev = opened(read_oserror_at=0)
    with pytest.raises(TransportIOError) as ei:
        t.require_clean()
    assert isinstance(ei.value, OSError) and isinstance(ei.value.__cause__, OSError)
    assert "FAILED: OSError" in t.drain_info["outcome"] and t.failure is not None
    assert len(hid.enumerate_calls) == 1                                 # no probing after the failure


def test_unplug_during_drain_is_an_io_error_not_a_confirmed_disconnect():
    t, _, dev = opened()
    dev.unplug()
    with pytest.raises(TransportIOError):
        t.require_clean()


def test_keyboard_interrupt_during_drain_propagates_and_latches():
    t, _, dev = opened(read_interrupt_at=0)
    with pytest.raises(KeyboardInterrupt):
        t.require_clean()
    assert t.failure is not None and "KeyboardInterrupt" in t.drain_info["outcome"]


def test_drain_requires_a_usable_session():
    with pytest.raises(TransportSessionError, match="not open"):
        Mi01Transport(hid_module=FakeHid()).require_clean()
    t, _, dev = opened()
    dev.preload(1)
    with pytest.raises(StaleInputError):
        t.require_clean()
    with pytest.raises(TransportSessionError, match="already failed"):
        t.drain_stale()


# ---------------------------------------------------------------- residual uncertainty: what response validation does and does not catch
def _groups():
    return {"read": read_state_step().packets, "write": write_rgb_step(RgbBuffer(bytes((i * 3) % 251 for i in range(384)))).packets}


@pytest.mark.parametrize("name", ["read", "write"])
def test_residual_a_stale_reply_to_the_previous_packet_never_validates_as_the_next_reply(name):
    """If a late reply slips in AFTER the drain, response validation rejects it for every adjacent pair of the validated sequences."""
    pk = _groups()[name]
    dev = FakeHid().device()
    replies = [dev.reply_for(p) for p in pk]
    for i in range(1, len(pk)):
        with pytest.raises(P.ProtocolError):
            P.validate_response(pk[i], replies[i - 1])


def test_residual_b_a_stale_reply_to_the_SAME_first_packet_is_indistinguishable_from_the_real_one():
    """The honest limit: a stale AA 10 reply is byte-identical to the genuine reply to a new AA 10. Validation cannot see it; the skew
    surfaces one exchange later (the next reply is the genuine AA 10 reply, not AA 14)."""
    pk = read_state_step().packets
    t, _, dev = opened()
    t.require_clean()                                                    # clean at this moment
    dev.queue.append(dev.reply_for(pk[0]))                               # ... then a late AA 10 reply arrives
    t.exchange(pk[0])                                                    # accepted (it IS a valid reply to AA 10)
    with pytest.raises(UnexpectedReply):
        t.exchange(pk[1])                                                # skew detected here, session latched, nothing further is sent
    assert t.failure is not None and len(dev.written) == 2


def test_residual_c_a_late_reply_after_the_drain_fails_closed_in_a_real_sequence():
    pk = read_state_step().packets
    t, _, dev = opened()
    t.require_clean()
    dev.queue.append(dev.reply_for(pk[2]))                               # a stale AA 14 (offset 56) reply
    with pytest.raises(UnexpectedReply):
        t.exchange(pk[0])
    assert len(dev.written) == 1                                         # stopped on the very first exchange; no retry, no resend
