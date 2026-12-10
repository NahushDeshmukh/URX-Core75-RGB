"""H1: a deterministic fake keyboard, a fake device, a simulated packet transport and a fake finder, all with scripted fault injection.

NOTHING HERE TOUCHES REAL HARDWARE: no `hid`, no enumeration, no packets leave the process.

What the simulation ASSUMES (not protocol facts): that each AA 23 chunk is applied when it is received. The real device's behaviour on
an interrupted write is UNKNOWN (docs/protocol.md); the simulation only lets tests exercise the manager's reaction to such a state.

Faults are scripted, never random: `FaultPlan().add(kind, op, nth, **params)` fires on the `nth` occurrence of `op`.
  FakeDevice ops:   "read_state", "write_rgb"
  SimTransport ops: "AA10", "AA11", "AA14", "AA22", "AA23" (each exchange of that command)
Kinds: TIMEOUT, DISCONNECT, PARTIAL_WRITE, BAD_ACK, READBACK_MISMATCH, ACK_WITHOUT_APPLY. No fault = a successful operation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from ..protocol import (ACK, ALLOWED_DEFAULT, CMD_READ_RGB, CMD_READ_SETTINGS, CMD_WRITE_RGB, HEADER_LEN, PACKET_LEN, RGB_LAYOUT,
                        RGB_LEN, SETTINGS_LEN, validate_packet)
from .interfaces import (BadAcknowledgement, DeviceFinder, DeviceInfo, DeviceSnapshot, HardwareError, KeyboardDevice,
                         PartialWriteError, TransportDisconnected, TransportFault, TransportTimeout, WriteReceipt)

URX_VID, URX_PID = 0x36B0, 0x3021
FAKE_URX_INFO = DeviceInfo("urx_core75_se", URX_VID, URX_PID, "simulated URX Core75 SE (no hardware)")


class FaultKind(Enum):
    TIMEOUT = "timeout"                       # no reply; nothing applied unless params applied=True
    DISCONNECT = "disconnect"                 # the link drops at this operation; that operation applies nothing
    PARTIAL_WRITE = "partial_write"           # device: params chunks=k (k whole chunks applied, then the link drops);
    #                                           transport: that AA 23 chunk is applied only for its first params bytes=n, then the link drops
    BAD_ACK = "bad_ack"                       # a reply arrives but is not a valid acknowledgement; nothing applied unless applied=True
    READBACK_MISMATCH = "readback_mismatch"   # a read returns different bytes: params corrupt={offset: value}
    ACK_WITHOUT_APPLY = "ack_without_apply"   # a valid acknowledgement, but the write was NOT applied (acknowledged != verified)


@dataclass(frozen=True)
class Fault:
    kind: FaultKind
    op: str
    nth: int = 1
    params: dict = field(default_factory=dict)


class FaultPlan:
    def __init__(self):
        self._faults: list = []
        self._counts: dict = {}
        self.fired: list = []

    def add(self, kind: FaultKind, op: str, nth: int = 1, **params) -> "FaultPlan":
        if not isinstance(kind, FaultKind) or type(nth) is not int or nth < 1 or not isinstance(op, str):
            raise ValueError("fault needs a FaultKind, an operation name and nth >= 1")
        self._faults.append(Fault(kind, op, nth, dict(params)))
        return self

    def next(self, op: str) -> Fault | None:
        """Count one occurrence of `op`; return the fault scheduled for exactly this occurrence (each fires once)."""
        n = self._counts[op] = self._counts.get(op, 0) + 1
        for f in self._faults:
            if f.op == op and f.nth == n:
                self.fired.append((op, n, f.kind))
                return f
        return None

    def count(self, op: str) -> int:
        return self._counts.get(op, 0)


SIM_DEFAULT_MAX_PACKETS = 40     # mirrors src.hid_device.MAX_PACKETS_PER_SESSION (a test pins the two together)


class PacketCapReached(TransportFault):
    """The simulated session reached its packet cap; the packet was NOT sent (like the real transport's TransportError)."""


def default_rgb() -> bytes:
    """A deterministic, non-trivial buffer (every LED has a distinct-looking colour), so preservation bugs cannot hide in zeros."""
    return bytes((i * 37 + 11) % 256 for i in range(RGB_LEN))


class FakeKeyboard:
    """The simulated device state shared by FakeDevice and SimTransport."""

    def __init__(self, rgb: bytes | None = None, settings: bytes | None = None):
        self.rgb = bytearray(default_rgb() if rgb is None else rgb)
        self.settings = bytearray(bytes(SETTINGS_LEN) if settings is None else settings)
        if len(self.rgb) != RGB_LEN or len(self.settings) != SETTINGS_LEN:
            raise ValueError("bad fake keyboard state size")
        self.connected = True
        self.reads = 0                 # whole-buffer reads served
        self.write_attempts = 0        # write operations that reached the keyboard
        self.chunks_applied = 0
        self.ops: list = []            # audit trail of everything that reached the keyboard

    def unplug(self) -> None:
        self.connected = False

    def plug(self) -> None:
        self.connected = True

    def apply_chunk(self, offset: int, data: bytes) -> None:
        self.rgb[offset: offset + len(data)] = data
        self.chunks_applied += 1

    @property
    def rgb_bytes(self) -> bytes:
        return bytes(self.rgb)

    @property
    def touched(self) -> bool:
        """True if anything at all reached the keyboard (reads or writes)."""
        return bool(self.ops)


class FakeDevice(KeyboardDevice):
    """Buffer-level fake. Faults are looked up per operation in `plan`."""

    def __init__(self, keyboard: FakeKeyboard, plan: FaultPlan | None = None, info: DeviceInfo = FAKE_URX_INFO):
        self.keyboard = keyboard
        self.plan = plan if plan is not None else FaultPlan()
        self._info = info
        self.closed = False

    @property
    def info(self) -> DeviceInfo:
        return self._info

    def _gate(self, op: str):
        if self.closed:
            raise HardwareError("device is closed")
        if not self.keyboard.connected:
            raise TransportDisconnected("device is not connected")
        return self.plan.next(op)

    def read_state(self) -> DeviceSnapshot:
        f = self._gate("read_state")
        kb = self.keyboard
        kb.ops.append("read")
        if f is not None:
            if f.kind is FaultKind.TIMEOUT:
                raise TransportTimeout("simulated read timeout")
            if f.kind is FaultKind.DISCONNECT:
                kb.unplug()
                raise TransportDisconnected("simulated disconnect during read")
            if f.kind is FaultKind.BAD_ACK:
                raise BadAcknowledgement("simulated invalid acknowledgement during read")
        kb.reads += 1
        rgb = bytearray(kb.rgb)
        if f is not None and f.kind is FaultKind.READBACK_MISMATCH:
            for off, val in f.params.get("corrupt", {0: (rgb[0] ^ 0xFF)}).items():
                rgb[off] = val
        return DeviceSnapshot(bytes(rgb), bytes(kb.settings))

    def write_rgb(self, rgb: bytes) -> WriteReceipt:
        if type(rgb) is not bytes or len(rgb) != RGB_LEN:
            raise HardwareError(f"write buffer must be {RGB_LEN} bytes")
        f = self._gate("write_rgb")
        kb = self.keyboard
        kb.write_attempts += 1
        kb.ops.append("write")
        kind = None if f is None else f.kind
        if kind is FaultKind.TIMEOUT:
            if f.params.get("applied", False):
                self._apply(rgb, len(RGB_LAYOUT))
            raise TransportTimeout("simulated write timeout (whether anything was applied is unknown)")
        if kind is FaultKind.DISCONNECT:
            kb.unplug()
            raise TransportDisconnected("simulated disconnect before the write was applied")
        if kind is FaultKind.PARTIAL_WRITE:
            k = max(0, min(int(f.params.get("chunks", 3)), len(RGB_LAYOUT) - 1))
            self._apply(rgb, k)
            kb.unplug()
            raise PartialWriteError(f"simulated link loss after {k} of {len(RGB_LAYOUT)} chunks", k, disconnected=True)
        if kind is FaultKind.BAD_ACK:
            if f.params.get("applied", False):
                self._apply(rgb, len(RGB_LAYOUT))
            raise BadAcknowledgement("simulated invalid write acknowledgement")
        if kind is FaultKind.ACK_WITHOUT_APPLY:
            return WriteReceipt(True, len(RGB_LAYOUT), "simulated: acknowledged but NOT applied")
        self._apply(rgb, len(RGB_LAYOUT))
        return WriteReceipt(True, len(RGB_LAYOUT))

    def _apply(self, rgb: bytes, chunks: int) -> None:
        for off, n in RGB_LAYOUT[:chunks]:
            self.keyboard.apply_chunk(off, rgb[off: off + n])

    def close(self) -> None:
        self.closed = True


class SimTransport:
    """Packet-level simulation of the MI_01 link: validates every request with the existing `validate_packet` (so AA 15 and anything off
    the allow-list is refused exactly as in the real transport) and answers like the captured device (header echo, byte 7 = 0x55,
    write replies echo the payload). Reply VALIDATION is the caller's job (`protocol.validate_response`), as with the real transport."""

    def __init__(self, keyboard: FakeKeyboard, plan: FaultPlan | None = None, max_packets: int = SIM_DEFAULT_MAX_PACKETS):
        if type(max_packets) is not int or max_packets < 1:
            raise ValueError("max_packets must be a positive int")
        self.keyboard = keyboard
        self.plan = plan if plan is not None else FaultPlan()
        self.max_packets = max_packets  # per-session cap, ENFORCED like Mi01Transport (default 40); H4.1 opens one transport per operation
        self.closed = False
        self.sent: list = []           # every request that was accepted for sending

    @property
    def packets_remaining(self) -> int:
        return max(0, self.max_packets - len(self.sent))

    def exchange(self, packet: bytes) -> bytes:
        if self.closed:
            raise HardwareError("transport is closed")
        if len(self.sent) >= self.max_packets:                 # same order as the real transport: cap first, then validation
            raise PacketCapReached(f"per-session packet cap ({self.max_packets}) reached: nothing sent")
        cmd = validate_packet(packet, ALLOWED_DEFAULT)         # raises ProtocolError for AA 15 or any other command
        if not self.keyboard.connected:
            raise TransportDisconnected("device is not connected")
        f = self.plan.next(f"AA{cmd:02X}")
        kb = self.keyboard
        kb.ops.append(f"AA {cmd:02X}")
        self.sent.append(bytes(packet))
        off, ln = int.from_bytes(packet[2:4], "little"), int.from_bytes(packet[4:6], "little")
        kind = None if f is None else f.kind
        if kind is FaultKind.TIMEOUT:
            if f.params.get("applied", False) and cmd == CMD_WRITE_RGB:
                kb.apply_chunk(off, bytes(packet[HEADER_LEN: HEADER_LEN + ln]))
            raise TransportTimeout(f"simulated timeout on AA {cmd:02X}")
        if kind is FaultKind.DISCONNECT:
            kb.unplug()
            raise TransportDisconnected(f"simulated disconnect on AA {cmd:02X}")
        if kind is FaultKind.PARTIAL_WRITE and cmd == CMD_WRITE_RGB:
            n = max(0, min(int(f.params.get("bytes", ln // 2)), ln))
            if n:
                kb.rgb[off: off + n] = packet[HEADER_LEN: HEADER_LEN + n]
            kb.unplug()
            raise TransportDisconnected(f"simulated link loss inside the AA 23 chunk at offset {off} ({n} of {ln} bytes applied)")
        payload = bytes(packet[HEADER_LEN:])
        if cmd == CMD_WRITE_RGB:
            if kind is not FaultKind.ACK_WITHOUT_APPLY and not (kind is FaultKind.BAD_ACK and not f.params.get("applied", False)):
                kb.apply_chunk(off, bytes(packet[HEADER_LEN: HEADER_LEN + ln]))
        elif cmd == CMD_READ_RGB:
            data = bytearray(kb.rgb)
            if kind is FaultKind.READBACK_MISMATCH:
                for o, v in f.params.get("corrupt", {off: data[off] ^ 0xFF}).items():
                    data[o] = v
            payload = bytes(data[off: off + ln]).ljust(PACKET_LEN - HEADER_LEN, b"\x00")
            kb.reads += (1 if off == RGB_LAYOUT[-1][0] else 0)
        elif cmd == CMD_READ_SETTINGS:
            payload = bytes(kb.settings[off: off + ln]).ljust(PACKET_LEN - HEADER_LEN, b"\x00")
        ack = 0x00 if kind is FaultKind.BAD_ACK else ACK
        return bytes(packet[:7]) + bytes([ack]) + payload

    def close(self) -> None:
        self.closed = True


class FakeFinder(DeviceFinder):
    """Detection and opening of the fake keyboard. Counts calls so tests can prove nothing happens implicitly."""

    def __init__(self, keyboard: FakeKeyboard, plan: FaultPlan | None = None, info: DeviceInfo = FAKE_URX_INFO, present: bool = True):
        self.keyboard = keyboard
        self.plan = plan if plan is not None else FaultPlan()
        self.info = info
        self.present = present
        self.find_calls = 0
        self.open_calls = 0
        self.budgets: list = []
        self.devices: list = []

    def find(self) -> list:
        self.find_calls += 1
        return [self.info] if self.present and self.keyboard.connected else []

    def open(self, info: DeviceInfo, *, budget: int | None) -> FakeDevice:
        self.open_calls += 1
        self.budgets.append(budget)                  # what each operation session asked for (the buffer-level fake has no packets)
        if not self.keyboard.connected or not self.present:
            raise TransportDisconnected("no device to open")
        dev = FakeDevice(self.keyboard, self.plan, info)
        self.devices.append(dev)
        return dev
