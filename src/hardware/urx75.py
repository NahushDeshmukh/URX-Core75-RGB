"""H2: `Urx75Device`, the adapter between the hardware abstraction (KeyboardDevice) and the validated URX Core75 SE protocol.

SIMULATION ONLY IN THIS MILESTONE. The constructor accepts exactly the transport types in `ALLOWED_TRANSPORT_TYPES`, which is
`(SimTransport,)`. The real `Mi01Transport` is refused; nothing here imports `hid` / `src.hid_device`, enumerates devices or opens a
handle. This whitelist guards against ACCIDENTAL hardware access; it is not a security boundary (anyone can edit this file).

No protocol is re-implemented: the packet groups come from `src.controller.read_state_step` / `write_rgb_step` (which use
`protocol.read_packets` / `write_rgb_packets`), every group is checked with `validate_step`, every packet with `validate_packet`
against the DEFAULT allow-list (AA 15 is therefore impossible), every reply with `validate_response`, and data is reassembled with
`rgb_payload` / `settings_payload`. The adapter enforces NO authorization; `DeviceManager` is the only gate (as with FakeDevice).

Write failure policy (approved decision D1): once the FIRST AA 23 packet has been transmitted, ANY failure (timeout, disconnect, bad
acknowledgement, packet cap, anything else) raises `PartialWriteError`. The device may hold a mixture of old and new data even when no
acknowledgement arrived. `chunks_applied` counts chunks ACKNOWLEDGED, a lower bound on what the device applied. There is no retry, no
resend and no recovery, and the device object refuses every further operation afterwards.

Vocabulary: a returned WriteReceipt means ACKNOWLEDGED only. VERIFIED exists solely as the manager's byte-for-byte read-back result.
"""
from __future__ import annotations

from ..controller import read_state_step, write_rgb_step
from ..protocol import (ALLOWED_DEFAULT, RGB_LAYOUT, ProtocolError, rgb_payload, settings_payload, validate_packet, validate_response,
                        validate_step)
from ..rgb_buffer import RgbBuffer
from .fake import URX_PID, URX_VID, SimTransport
from .interfaces import (BadAcknowledgement, DeviceInfo, DeviceSnapshot, HardwareError, KeyboardDevice, PartialWriteError,
                         TransportDisconnected, WriteReceipt)

ALLOWED_TRANSPORT_TYPES: tuple = (SimTransport,)       # exact types (subclasses are refused); no physical transport is listed
PHYSICAL_TRANSPORT_APPROVED = False                    # reserved for a future, separately reviewed milestone; must stay False in H2
URX75_INFO = DeviceInfo("urx_core75_se", URX_VID, URX_PID, "URX Core75 SE protocol adapter (simulated transport only in H2)")


class TransportNotApproved(HardwareError):
    """The transport is not on the H2 whitelist (only the simulated transport is allowed)."""


class Urx75Device(KeyboardDevice):
    def __init__(self, transport, info: DeviceInfo = URX75_INFO):
        if PHYSICAL_TRANSPORT_APPROVED or type(transport) not in ALLOWED_TRANSPORT_TYPES:
            raise TransportNotApproved(f"transport {type(transport).__name__} is not approved: H2 accepts only "
                                       f"{[t.__name__ for t in ALLOWED_TRANSPORT_TYPES]}")
        self._t = transport
        self._info = info
        self._settings: bytes | None = None      # settings block of the most recent COMPLETE read; the write group must match it
        self._poisoned: str | None = None        # set after a partial write: the device object is then unusable
        self._closed = False

    @property
    def info(self) -> DeviceInfo:
        return self._info

    # -- internals --------------------------------------------------------------------------------------------------------
    def _check_usable(self) -> None:
        if self._closed:
            raise HardwareError("device is closed")
        if self._poisoned:
            raise HardwareError(f"device unusable after a possible partial write ({self._poisoned}); no retry, no recovery here")

    def _exchange(self, pkt: bytes) -> bytes:
        validate_packet(pkt, ALLOWED_DEFAULT)                # single chokepoint: AA 15 / anything off the allow-list never leaves
        resp = self._t.exchange(pkt)
        try:
            validate_response(pkt, resp)
        except ProtocolError as e:
            raise BadAcknowledgement(f"invalid reply to AA {pkt[1]:02X}: {e}") from e
        return resp

    # -- KeyboardDevice ---------------------------------------------------------------------------------------------------
    def read_state(self) -> DeviceSnapshot:
        self._check_usable()
        self._settings = None                                # a failed read leaves no stale reference behind
        step = read_state_step()
        validate_step(step.kind, step.packets)
        replies = [self._exchange(p) for p in step.packets]  # AA10, AA14 x2, AA22 x7, AA11
        settings = settings_payload(replies[1:3])
        snap = DeviceSnapshot(rgb_payload(replies[3:10]), settings)
        self._settings = settings
        return snap

    def write_rgb(self, rgb: bytes) -> WriteReceipt:
        self._check_usable()
        if self._settings is None:
            raise HardwareError("no complete read precedes this write: the settings block to compare against is unknown (nothing sent)")
        step = write_rgb_step(RgbBuffer(rgb))                # ProtocolError for a wrong length/type, before anything is sent
        validate_step(step.kind, step.packets)
        pk = step.packets
        head = [self._exchange(p) for p in pk[:3]]           # AA10, AA14 x2: no RGB data yet, so a failure here applied nothing
        if settings_payload(head[1:3]) != self._settings:
            raise HardwareError("settings block changed since the last read: stopping before any AA 23 is sent")
        acked = 0
        try:
            for p in pk[3:10]:                               # the first AA 23 transmitted here is the point of no return
                self._exchange(p)
                acked += 1
            self._exchange(pk[10])                           # AA11
        except Exception as e:
            self._poisoned = f"{type(e).__name__} after {acked}/{len(RGB_LAYOUT)} AA 23 acknowledged"
            raise PartialWriteError(f"write failed after the first AA 23 was sent ({self._poisoned}): {e}; the keyboard may hold a "
                                    "PARTIAL state", acked,
                                    disconnected=isinstance(e, TransportDisconnected)) from e
        return WriteReceipt(True, acked, "acknowledged by 7 AA 23 replies and AA 11; NOT verified")

    def close(self) -> None:
        self._closed = True
        self._t.close()
