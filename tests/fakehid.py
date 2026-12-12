"""Scriptable FAKE `hid` module for the real-transport tests (H4.2). Pure Python: nothing here imports `hid`, enumerates a device, opens a
handle or touches USB. It models the cython-hidapi surface `Mi01Transport` uses (enumerate / device().open_path / set_nonblocking / write /
read / close) and answers like the captured keyboard (header echo, byte 7 = 0x55, write replies echo the payload).

Faults are scripted per call index (0-based) so every failure path can be hit deterministically:
  write_oserror_at / read_oserror_at, short_write_at (value returned instead of 65), no_reply_at (reply withheld; goes to `late` and can be
  released later with `release_late()`), malformed_at ({n: 'short' | 'magic'}), wrong_echo_at (reply for another offset), bad_ack_at,
  interrupt_write_at (raises KeyboardInterrupt). `preload(k)` queues k stale reports; `unplug()` makes every later call raise OSError.
"""
from __future__ import annotations

import struct

MI01 = {"vendor_id": 0x36B0, "product_id": 0x3021, "interface_number": 1, "usage_page": 0xFF60, "usage": 0x61,
        "path": b"HID#VID_36B0&PID_3021&MI_01#8&fake&0&0000#{guid}"}
COL05 = dict(MI01, interface_number=2, usage_page=0xFF00, usage=1, path=b"HID#VID_36B0&PID_3021&MI_02&Col05#8&fake&0&0004#{guid}")

RGB = bytes((i * 7) % 251 for i in range(384))
SETTINGS = bytes([0, 0, 0xFD, 0x78, 3] + list(range(59)))


class FakeHidDevice:
    def __init__(self, owner: "FakeHid", faults: dict):
        self.owner, self.faults = owner, dict(faults)
        self.rgb, self.settings = bytearray(owner.rgb), bytearray(owner.settings)
        self.queue: list[bytes] = list(owner.backlog)       # reports already pending when this handle is opened
        self.late: list[bytes] = []                         # replies withheld by `no_reply_at`
        self.written: list[bytes] = []                      # exactly what write() received (65 bytes each)
        self.read_calls: list[tuple] = []
        self.opened_path = None
        self.is_open = False
        self.close_calls = 0
        self.nonblocking_calls: list = []
        self.gone = False

    # --- lifecycle -------------------------------------------------------------------------------------------------
    def open_path(self, path):
        if self.faults.get("open_oserror"):
            raise OSError("open_path failed (fake)")
        self.opened_path, self.is_open = path, True

    def set_nonblocking(self, v):
        self.nonblocking_calls.append(v)
        if self.faults.get("nonblocking_oserror"):
            raise OSError("set_nonblocking failed (fake)")

    def close(self):
        self.close_calls += 1
        self.is_open = False

    # --- helpers for tests ---------------------------------------------------------------------------------------------
    def preload(self, k: int = 1, report: bytes | None = None) -> None:
        self.queue.extend([report or (b"\xaa" + bytes(63))] * k)

    def release_late(self) -> None:
        self.queue.extend(self.late)
        self.late.clear()

    def unplug(self) -> None:
        self.gone = True
        self.owner.devices = []

    def reply_for(self, pkt: bytes) -> bytes:
        cmd = pkt[1]
        off, ln = struct.unpack_from("<HH", pkt, 2)
        rep = bytearray(pkt)
        rep[7] = 0x55
        if cmd == 0x22:
            rep[8:8 + ln] = self.rgb[off:off + ln]
        elif cmd == 0x14:
            rep[8:8 + ln] = self.settings[off:off + ln]
        elif cmd == 0x23:
            self.rgb[off:off + ln] = pkt[8:8 + ln]
        return bytes(rep)

    # --- I/O ---------------------------------------------------------------------------------------------------------
    def write(self, buf):
        n = len(self.written)
        if self.gone or self.faults.get("write_oserror_at") == n:
            raise OSError("write error (fake)")
        if self.faults.get("interrupt_write_at") == n:
            raise KeyboardInterrupt()
        self.written.append(bytes(buf))
        if self.faults.get("short_write_at") == n:
            return self.faults.get("short_write_ret", -1)
        pkt = bytes(buf[1:])
        rep = self.reply_for(pkt)
        if self.faults.get("bad_ack_at") == n:
            rep = rep[:7] + b"\x00" + rep[8:]
        if self.faults.get("wrong_echo_at") == n:
            rep = rep[:2] + struct.pack("<H", 56) + rep[4:] if pkt[1] != 0x10 else b"\xaa\x11" + rep[2:]
        kind = self.faults.get("malformed_at", {}).get(n)
        if kind == "short":
            rep = rep[:10]
        elif kind == "magic":
            rep = b"\x00" + rep[1:]
        if self.faults.get("no_reply_at") == n:
            self.late.append(rep)
            return len(buf)
        self.queue.append(rep)
        return len(buf)

    def read(self, n, timeout_ms=0):
        self.read_calls.append((n, timeout_ms))
        if timeout_ms <= 0:
            raise AssertionError("read(timeout_ms<=0) would block forever in cython-hidapi 0.15.0")
        if self.gone or self.faults.get("read_oserror_at") == len(self.read_calls) - 1:
            raise OSError("read error (fake)")
        if self.faults.get("read_interrupt_at") == len(self.read_calls) - 1:
            raise KeyboardInterrupt()
        if self.queue:
            return list(self.queue.pop(0))
        return []                                           # nothing within the timeout


class FakeHid:
    """The module object handed to `Mi01Transport(hid_module=...)`. One new FakeHidDevice per `device()` call."""

    def __init__(self, devices=(MI01,), rgb: bytes = RGB, settings: bytes = SETTINGS, backlog=(), **faults):
        self.devices = list(devices)
        self.rgb, self.settings, self.backlog, self.faults = rgb, settings, list(backlog), faults
        self.enumerate_calls: list = []
        self.created: list[FakeHidDevice] = []
        self.enumerate_oserror = False

    def enumerate(self, vid, pid):
        self.enumerate_calls.append((vid, pid))
        if self.enumerate_oserror:
            raise OSError("enumerate failed (fake)")
        return list(self.devices)

    def device(self):
        d = FakeHidDevice(self, self.faults)
        self.created.append(d)
        return d
