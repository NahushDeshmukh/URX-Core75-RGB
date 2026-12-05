"""Mi01Transport.open()/close() lifecycle, tested with a fake hid module only (no `hid` import, no hardware)."""
import sys

import pytest

from src.hid_device import Mi01Transport, TransportError

MI01 = {"vendor_id": 0x36B0, "product_id": 0x3021, "interface_number": 1, "usage_page": 0xFF60, "usage": 0x61,
        "path": b"HID#VID_36B0&PID_3021&MI_01#8&abc&0&0000#{guid}"}
COL05 = dict(MI01, interface_number=2, usage_page=0xFF00, usage=1,
             path=b"HID#VID_36B0&PID_3021&MI_02&Col05#8&abc&0&0004#{guid}")


class FakeHidDevice:
    def __init__(self, owner, fail_open=False, fail_nonblocking=False, fail_close=False):
        self.owner, self.fail_open, self.fail_nb, self.fail_close = owner, fail_open, fail_nonblocking, fail_close
        self.opened_path = None
        self.is_open = False
        self.close_calls = 0
        self.nonblocking_calls = []
        self.transport = None                 # set by the test to observe retention during configuration

    def open_path(self, path):
        if self.fail_open:
            raise OSError("open failed")
        self.opened_path, self.is_open = path, True

    def set_nonblocking(self, v):
        self.nonblocking_calls.append(v)
        if self.transport is not None:
            assert self.transport._dev is self, "handle must already be retained while configuring"
        if self.fail_nb:
            raise OSError("set_nonblocking failed")

    def close(self):
        self.close_calls += 1
        self.is_open = False
        if self.fail_close:
            raise OSError("close failed")


class FakeHid:
    def __init__(self, devices=(MI01,), **dev_kwargs):
        self.devices, self.dev_kwargs = list(devices), dev_kwargs
        self.enumerate_calls, self.created = [], []

    def enumerate(self, vid, pid):
        self.enumerate_calls.append((vid, pid))
        return list(self.devices)

    def device(self):
        d = FakeHidDevice(self, **self.dev_kwargs)
        self.created.append(d)
        return d


def test_success_retains_handle_and_sets_blocking_mode():
    hid = FakeHid()
    t = Mi01Transport(hid_module=hid)
    hid.dev_kwargs = {}
    info = t.open()
    dev = hid.created[0]
    assert t._dev is dev and dev.is_open and dev.opened_path == MI01["path"]
    assert dev.nonblocking_calls == [0] and info["interface_number"] == 1
    t.close()
    assert t._dev is None and not dev.is_open and dev.close_calls == 1


def test_configuration_failure_closes_the_handle_and_propagates():
    hid = FakeHid(fail_nonblocking=True)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(OSError, match="set_nonblocking failed"):
        t.open()
    dev = hid.created[0]
    assert dev.close_calls == 1 and not dev.is_open       # handle closed exactly once
    assert t._dev is None                                  # transport is not left half-open
    t.close()                                              # later close() (the caller's finally) is a safe no-op
    assert dev.close_calls == 1


def test_handle_is_retained_before_configuration_runs():
    hid = FakeHid()
    t = Mi01Transport(hid_module=hid)
    real = hid.device
    def device():
        d = real()
        d.transport = t                                    # the fake asserts t._dev is d inside set_nonblocking
        return d
    hid.device = device
    t.open()
    assert hid.created[0].nonblocking_calls == [0]


def test_failed_configuration_with_failing_close_still_clears_transport():
    hid = FakeHid(fail_nonblocking=True, fail_close=True)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(OSError):                           # close() error surfaces; original failure is its __context__
        t.open()
    assert t._dev is None and hid.created[0].close_calls == 1


def test_open_path_failure_retains_nothing():
    hid = FakeHid(fail_open=True)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(OSError, match="open failed"):
        t.open()
    assert t._dev is None and hid.created[0].close_calls == 0 and hid.created[0].nonblocking_calls == []


def test_second_open_is_refused_without_touching_hid():
    hid = FakeHid()
    t = Mi01Transport(hid_module=hid)
    t.open()
    with pytest.raises(TransportError, match="already open"):
        t.open()
    assert len(hid.enumerate_calls) == 1 and len(hid.created) == 1
    assert t._dev is hid.created[0] and hid.created[0].is_open     # first handle untouched


def test_reopen_after_close_is_allowed():
    hid = FakeHid()
    t = Mi01Transport(hid_module=hid)
    t.open(); t.close(); t.open()
    assert len(hid.created) == 2 and hid.created[0].close_calls == 1 and hid.created[1].is_open


def test_close_is_idempotent_and_forgets_handle_even_if_close_raises():
    hid = FakeHid(fail_close=True)
    t = Mi01Transport(hid_module=hid)
    t.open()
    with pytest.raises(OSError):
        t.close()
    assert t._dev is None
    t.close()                                              # second call: nothing left to close, no error
    assert hid.created[0].close_calls == 1


@pytest.mark.parametrize("devices", [[COL05], [], [MI01, MI01], [dict(MI01, path=b"HID#VID_36B0&PID_3021&MI_02#x")]])
def test_mi01_selection_restrictions_unchanged_no_device_created(devices):
    hid = FakeHid(devices=devices)
    t = Mi01Transport(hid_module=hid)
    with pytest.raises(TransportError):
        t.open()
    assert hid.created == [] and t._dev is None            # nothing is even constructed for a bad selection


def test_col05_is_never_opened_even_next_to_mi01():
    hid = FakeHid(devices=[COL05, MI01])
    Mi01Transport(hid_module=hid).open()
    assert hid.created[0].opened_path == MI01["path"]


def test_fake_hid_used_so_real_hid_module_is_never_imported():
    before = "hid" in sys.modules
    Mi01Transport(hid_module=FakeHid()).open()
    assert ("hid" in sys.modules) == before
