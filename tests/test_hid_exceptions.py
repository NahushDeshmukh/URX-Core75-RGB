"""H4.2a: typed transport exceptions, packet accounting and the failure latch of `Mi01Transport`. Fake hid module only: the real `hid` is
never imported (an autouse tripwire makes `import hid` fail), nothing is enumerated, opened or sent."""
import sys

import pytest

from src import hid_device as H
from src import protocol as P
from src.controller import read_state_step
from src.hid_device import (DeviceNotPresentError, MalformedReply, Mi01Transport, OpenIOError, PacketCapExhausted, ReplyError, ReplyTimeout,
                            TransportError, TransportIOError, TransportOpenError, TransportSessionError, TransportWriteError,
                            UnexpectedReply)
from tests.fakehid import COL05, MI01, FakeHid


@pytest.fixture(autouse=True)
def no_real_hid(monkeypatch):
    monkeypatch.setitem(sys.modules, "hid", None)          # `import hid` now raises ImportError: a lazy real import cannot happen silently


def opened(max_packets=40, **faults):
    hid = FakeHid(**faults)
    t = Mi01Transport(hid_module=hid, max_packets=max_packets)
    t.open()
    return t, hid, hid.created[0]


AA10 = P.control_packet(0x10)


# ---------------------------------------------------------------- hierarchy and compatibility
def test_every_new_type_is_a_transport_error_and_runtime_error():
    for cls in (TransportOpenError, DeviceNotPresentError, OpenIOError, TransportSessionError, PacketCapExhausted, ReplyTimeout,
                TransportWriteError, TransportIOError, ReplyError, MalformedReply, UnexpectedReply, H.StaleInputError, H.DrainFailed):
        assert issubclass(cls, TransportError) and issubclass(cls, RuntimeError), cls


def test_os_level_failures_are_also_oserror_so_old_handlers_still_match():
    assert issubclass(TransportIOError, OSError) and issubclass(OpenIOError, OSError)
    assert not issubclass(ReplyTimeout, OSError) and not issubclass(UnexpectedReply, OSError)


def test_reply_errors_share_a_base_and_selection_errors_share_a_base():
    assert issubclass(MalformedReply, ReplyError) and issubclass(UnexpectedReply, ReplyError)
    assert issubclass(DeviceNotPresentError, TransportOpenError) and issubclass(OpenIOError, TransportOpenError)


# ---------------------------------------------------------------- open / close / reopen
def test_open_close_and_reopen_in_separate_sessions():
    hid = FakeHid()
    for i in range(2):
        t = Mi01Transport(hid_module=hid)
        t.open()
        t.exchange(AA10)
        t.close()
    assert len(hid.created) == 2 and all(d.close_calls == 1 and not d.is_open for d in hid.created)
    assert all(d.opened_path == MI01["path"] for d in hid.created) and all(d.nonblocking_calls == [0] for d in hid.created)


def test_reopening_a_failed_session_is_refused_without_touching_hid():
    t, hid, dev = opened(no_reply_at=0)
    with pytest.raises(ReplyTimeout):
        t.exchange(AA10)
    t.close()
    with pytest.raises(TransportSessionError, match="already failed"):
        t.open()
    assert len(hid.created) == 1 and len(hid.enumerate_calls) == 1       # no new handle, no second enumeration


def test_open_refusals_are_typed():
    with pytest.raises(DeviceNotPresentError):
        Mi01Transport(hid_module=FakeHid(devices=[])).open()
    with pytest.raises(DeviceNotPresentError):
        Mi01Transport(hid_module=FakeHid(devices=[MI01, MI01])).open()
    with pytest.raises(DeviceNotPresentError):                           # a plain Col05 collection never even matches the MI_01 selection
        Mi01Transport(hid_module=FakeHid(devices=[COL05])).open()
    hid = FakeHid(devices=[dict(MI01, path=COL05["path"])])             # right usage numbers but a Col05 path: refused outright
    with pytest.raises(TransportOpenError) as ei:
        Mi01Transport(hid_module=hid).open()
    assert not isinstance(ei.value, DeviceNotPresentError) and hid.created == []


def test_oserror_during_open_is_typed_chained_and_leaves_nothing_open():
    hid = FakeHid(open_oserror=True)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(OpenIOError, match="open_path failed") as ei:
        t.open()
    assert isinstance(ei.value, OSError) and isinstance(ei.value.__cause__, OSError) and t._dev is None
    hid2 = FakeHid(nonblocking_oserror=True)
    t2 = Mi01Transport(hid_module=hid2)
    with pytest.raises(OpenIOError, match="set_nonblocking"):
        t2.open()
    assert hid2.created[0].close_calls == 1 and t2._dev is None          # handle closed, not leaked
    hid3 = FakeHid()
    hid3.enumerate_oserror = True
    with pytest.raises(OpenIOError, match="enumerate"):
        Mi01Transport(hid_module=hid3).open()
    assert hid3.created == []


# ---------------------------------------------------------------- packet accounting and cap
def test_packet_counting_and_remaining():
    t, _, dev = opened(max_packets=40)
    assert t.packets_remaining == 40
    for p in read_state_step().packets:
        t.exchange(p)
    assert t.sent == 11 and t.packets_remaining == 29 and len(dev.written) == 11


def test_cap_is_enforced_typed_and_not_a_latch():
    t, _, dev = opened(max_packets=2)
    t.exchange(AA10)
    t.exchange(AA10)
    for _ in range(2):                                                   # repeated refusals, nothing is ever written
        with pytest.raises(PacketCapExhausted, match="cap"):
            t.exchange(AA10)
    assert len(dev.written) == 2 and t.packets_remaining == 0 and t.failure is None


def test_real_cap_constant_is_unchanged():
    assert H.MAX_PACKETS_PER_SESSION == 40 and Mi01Transport(hid_module=object()).max_packets == 40


# ---------------------------------------------------------------- one test per failure kind (+ latch)
def assert_latched(t, dev, written_before):
    assert t.failure is not None
    reads = len(dev.read_calls)
    with pytest.raises(TransportSessionError, match="already failed"):
        t.exchange(AA10)
    assert len(dev.written) == written_before and len(dev.read_calls) == reads       # the refused exchange touched nothing


def test_timeout():
    t, _, dev = opened(no_reply_at=0)
    t.timeout_ms = 5
    with pytest.raises(ReplyTimeout, match="timeout"):
        t.exchange(AA10)
    assert_latched(t, dev, 1)


def test_late_reply_after_timeout_is_never_read_by_the_same_session():
    t, _, dev = opened(no_reply_at=0)
    with pytest.raises(ReplyTimeout):
        t.exchange(AA10)
    dev.release_late()                                                   # the late reply now sits in the queue
    reads = len(dev.read_calls)
    with pytest.raises(TransportSessionError):
        t.exchange(AA10)
    assert len(dev.read_calls) == reads and len(dev.queue) == 1          # not consumed, not matched to anything


@pytest.mark.parametrize("ret", [-1, 0, 64])
def test_short_or_failed_write(ret):
    t, _, dev = opened(short_write_at=0, short_write_ret=ret)
    with pytest.raises(TransportWriteError, match="short"):
        t.exchange(AA10)
    assert_latched(t, dev, 1)


def test_oserror_on_write_is_typed_chained_and_uncertain_not_disconnect():
    t, hid, dev = opened(write_oserror_at=0)
    with pytest.raises(TransportIOError) as ei:
        t.exchange(AA10)
    assert isinstance(ei.value, OSError) and isinstance(ei.value.__cause__, OSError) and "write error" in str(ei.value.__cause__)
    assert len(hid.enumerate_calls) == 1                                 # NO probing / extra enumeration to confirm a disconnect
    assert_latched(t, dev, 0)


def test_oserror_on_read_is_typed_chained_and_latches():
    t, hid, dev = opened(read_oserror_at=0)
    with pytest.raises(TransportIOError) as ei:
        t.exchange(AA10)
    assert isinstance(ei.value.__cause__, OSError) and len(hid.enumerate_calls) == 1
    assert "READ FAILED" in t.diag[-1]["outcome"]
    assert_latched(t, dev, 1)


def test_unplug_mid_session_is_just_an_io_error():
    t, hid, dev = opened()
    t.exchange(AA10)
    dev.unplug()
    with pytest.raises(TransportIOError):
        t.exchange(AA10)                                                 # never reported as a confirmed disconnect
    assert not hasattr(H, "TransportDeviceLost") and len(hid.enumerate_calls) == 1


@pytest.mark.parametrize("kind", ["short", "magic"])
def test_malformed_reply(kind):
    t, _, dev = opened(malformed_at={0: kind})
    with pytest.raises(MalformedReply, match="malformed reply"):
        t.exchange(AA10)
    assert_latched(t, dev, 1)


def test_unexpected_reply_wrong_echo_and_bad_ack_are_chained_from_the_protocol_error():
    for faults in ({"wrong_echo_at": 0}, {"bad_ack_at": 0}):
        t, _, dev = opened(**faults)
        with pytest.raises(UnexpectedReply, match="unexpected reply") as ei:
            t.exchange(AA10)
        assert isinstance(ei.value.__cause__, P.ProtocolError)
        assert_latched(t, dev, 1)


def test_keyboard_interrupt_propagates_unchanged_and_latches():
    t, _, dev = opened(interrupt_write_at=0)
    with pytest.raises(KeyboardInterrupt):
        t.exchange(AA10)
    assert t.failure is not None and t.failure.startswith("KeyboardInterrupt")


# ---------------------------------------------------------------- pre-send refusals send nothing and do not latch
def test_pre_send_refusals_do_not_latch():
    t, _, dev = opened()
    with pytest.raises(P.ProtocolError):
        t.exchange(bytes([0xAA, 0x30]) + bytes(62))
    with pytest.raises(P.ProtocolError):
        t.exchange(P.settings_commit_packets(bytes(64))[0])             # AA 15 is not on the default allow-list
    assert dev.written == [] and t.failure is None
    t.exchange(AA10)                                                     # still usable
    assert len(dev.written) == 1


def test_exchange_on_unopened_transport_is_a_session_error():
    with pytest.raises(TransportSessionError, match="not open"):
        Mi01Transport(hid_module=FakeHid()).exchange(AA10)


def test_second_open_is_a_session_error():
    t, hid, _ = opened()
    with pytest.raises(TransportSessionError, match="already open"):
        t.open()
    assert len(hid.created) == 1


def test_a_healthy_full_read_group_succeeds_and_does_not_latch():
    t, _, dev = opened()
    replies = [t.exchange(p) for p in read_state_step().packets]
    assert len(replies) == 11 and t.failure is None
    assert [w[2] for w in dev.written] == [0x10, 0x14, 0x14] + [0x22] * 7 + [0x11]


# ---------------------------------------------------------------- H4.2a closure: the four gaps found in the targeted review
def test_close_after_a_latched_failure_releases_the_handle_and_is_idempotent():
    t, hid, dev = opened(no_reply_at=0)
    with pytest.raises(ReplyTimeout):
        t.exchange(AA10)
    assert t.failure is not None and dev.is_open                          # latched, handle still held
    t.close()
    assert dev.close_calls == 1 and not dev.is_open and t._dev is None   # released although the session is latched
    t.close()
    t.close()
    assert dev.close_calls == 1                                           # idempotent: the handle is never closed twice
    assert t.failure is not None                                          # closing does not clear the latch
    with pytest.raises(TransportSessionError):
        t.exchange(AA10)                                                  # and a closed, failed transport still carries nothing
    assert dev.written == [dev.written[0]] and len(hid.created) == 1


def test_keyboard_interrupt_during_read_latches_propagates_unchanged_and_blocks_further_hid_operations():
    t, hid, dev = opened(read_interrupt_at=0)
    with pytest.raises(KeyboardInterrupt) as ei:
        t.exchange(AA10)
    assert type(ei.value) is KeyboardInterrupt and ei.value.__cause__ is None      # not translated, not wrapped
    assert t.failure is not None and t.failure.startswith("KeyboardInterrupt")
    writes, reads = len(dev.written), len(dev.read_calls)
    with pytest.raises(TransportSessionError, match="already failed"):
        t.exchange(AA10)
    with pytest.raises(TransportSessionError, match="already failed"):
        t.drain_stale()
    with pytest.raises(TransportSessionError, match="already failed"):
        t.require_clean()
    with pytest.raises(TransportSessionError, match="already open"):
        t.open()                                                           # still open: the 'already open' check answers first
    t.close()
    with pytest.raises(TransportSessionError, match="already failed"):
        t.open()                                                           # closed but failed: a new session is required
    assert (len(dev.written), len(dev.read_calls), len(hid.created), len(hid.enumerate_calls)) == (writes, reads, 1, 1)


def test_keyboard_interrupt_during_set_nonblocking_closes_the_partially_opened_handle_and_propagates_unchanged():
    class InterruptedConfig(FakeHid):
        def device(self):
            d = super().device()

            def set_nonblocking(v):
                d.nonblocking_calls.append(v)
                raise KeyboardInterrupt()
            d.set_nonblocking = set_nonblocking
            return d

    hid = InterruptedConfig()
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(KeyboardInterrupt) as ei:
        t.open()
    dev = hid.created[0]
    assert type(ei.value) is KeyboardInterrupt and ei.value.__cause__ is None
    assert dev.close_calls == 1 and not dev.is_open and t._dev is None   # the handle that had just been opened is closed
    assert dev.written == [] and dev.read_calls == []                     # nothing was sent or read
    assert t.failure is None                                              # no communication happened, so nothing latched
    with pytest.raises(TransportSessionError, match="not open"):
        t.exchange(AA10)


def test_double_failure_in_open_cleanup_actual_behaviour_is_documented():
    """set_nonblocking() fails AND the cleanup close() raises. ACTUAL behaviour (unchanged from before H4.2a, pinned by
    test_hid_lifecycle.test_failed_configuration_with_failing_close_still_clears_transport): the OSError from close() is the one that
    escapes, as a RAW OSError (not a TransportError / OpenIOError). The original set_nonblocking failure is NOT lost: Python records it as
    that exception's __context__. The transport is left closed and unusable-for-I/O either way."""
    class FailingClose(FakeHid):
        def device(self):
            d = super().device()

            def close():
                d.close_calls += 1
                raise OSError("close failed (fake)")
            d.close = close
            return d

    hid = FailingClose(nonblocking_oserror=True)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(OSError, match="close failed") as ei:
        t.open()
    dev = hid.created[0]
    assert type(ei.value) is OSError and not isinstance(ei.value, TransportError)          # raw: the typed OpenIOError is not raised
    assert isinstance(ei.value.__context__, OSError) and "set_nonblocking failed" in str(ei.value.__context__)   # original preserved
    assert dev.close_calls == 1                                           # close was attempted exactly once, never retried
    assert t._dev is None                                                 # the handle was forgotten first, so no stale 'open' transport
    t.close()                                                             # a later close() is a safe no-op
    assert dev.close_calls == 1 and t.failure is None
    with pytest.raises(TransportSessionError, match="not open"):
        t.exchange(AA10)


def test_real_hid_is_never_imported():
    assert sys.modules.get("hid") is None                                # the tripwire is still in place: nobody imported it
