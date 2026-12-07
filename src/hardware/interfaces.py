"""H0: hardware-facing interfaces and shared value types. Pure definitions: no USB, no hidapi, no I/O.

Vocabulary that must never be blurred (see ARCHITECTURE section 8):
  * ACKNOWLEDGED  = the device answered the write packets (WriteReceipt.acknowledged). It says nothing about the final RGB state.
  * VERIFIED      = a fresh read-back of the whole buffer equals the target (WriteOutcome.VERIFIED). Only this means "the keyboard holds it".
A WriteReceipt therefore has no `verified` field on purpose.
"""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from ..protocol import RGB_LEN, SETTINGS_LEN


class HardwareError(RuntimeError):
    """Base class of every error raised by the hardware layer."""


class TransportFault(HardwareError):
    """The link to the device misbehaved. The caller must stop (no retries)."""


class TransportTimeout(TransportFault):
    """No reply in time. Whether the device applied anything is UNKNOWN."""


class TransportDisconnected(TransportFault):
    """The device went away."""


class BadAcknowledgement(TransportFault):
    """The device replied, but not with a valid acknowledgement."""


class PartialWriteError(TransportFault):
    """A write was cut off after `chunks_applied` whole chunks (the device may hold a mixture of old and new data)."""

    def __init__(self, message: str, chunks_applied: int, disconnected: bool = False):
        super().__init__(message)
        self.chunks_applied = chunks_applied
        self.disconnected = disconnected     # True ONLY if the transport explicitly confirmed the device is gone (not for a mere timeout)


@dataclass(frozen=True)
class DeviceInfo:
    """What detection learns without sending any packet."""
    profile_id: str
    vendor_id: int
    product_id: int
    description: str = ""


@dataclass(frozen=True)
class DeviceSnapshot:
    """One fresh read: the 384-byte RGB buffer and the 64-byte settings block (read-only, never written back by this layer)."""
    rgb: bytes
    settings: bytes

    def __post_init__(self):
        if type(self.rgb) is not bytes or len(self.rgb) != RGB_LEN:
            raise HardwareError(f"snapshot RGB buffer must be {RGB_LEN} bytes")
        if type(self.settings) is not bytes or len(self.settings) != SETTINGS_LEN:
            raise HardwareError(f"snapshot settings block must be {SETTINGS_LEN} bytes")

    @property
    def rgb_sha256(self) -> str:
        return hashlib.sha256(self.rgb).hexdigest()


class WriteOutcome(Enum):
    NOT_SENT = "not_sent"                                # refused before any device contact
    ABORTED = "aborted"                                  # the write itself failed: the device state is UNKNOWN / possibly partial
    ACKNOWLEDGED_UNVERIFIED = "acknowledged_unverified"  # acknowledged, but the verifying read-back could not be completed
    VERIFICATION_FAILED = "verification_failed"          # acknowledged, read back, and the buffer is NOT the target
    VERIFIED = "verified"                                # read back and byte-for-byte equal to the target


@dataclass(frozen=True)
class WriteReceipt:
    """The device's acknowledgement of a write. NOT proof of the resulting RGB state."""
    acknowledged: bool
    chunks_acknowledged: int
    detail: str = ""


class Transport(Protocol):
    """Lock-step packet exchange (one 64-byte request -> one 64-byte reply). The real implementation is the existing
    `src.hid_device.Mi01Transport`, wrapped unmodified in a later stage; H1 only has the simulated one."""

    def exchange(self, packet: bytes) -> bytes: ...

    def close(self) -> None: ...


class KeyboardDevice(ABC):
    """A device that can be read and written as whole buffers. It enforces no authorization: the DeviceManager is the only gate."""

    @property
    @abstractmethod
    def info(self) -> DeviceInfo: ...

    @abstractmethod
    def read_state(self) -> DeviceSnapshot: ...

    @abstractmethod
    def write_rgb(self, rgb: bytes) -> WriteReceipt: ...

    @abstractmethod
    def close(self) -> None: ...


class DeviceFinder(ABC):
    """Detection and opening. `find` must be passive (enumeration only: no packets); `open` must not send packets either."""

    @abstractmethod
    def find(self) -> list: ...

    @abstractmethod
    def open(self, info: DeviceInfo) -> KeyboardDevice: ...
