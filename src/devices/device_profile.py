"""DeviceProfile: how one physical keyboard connects the generic RGB engine to real keys.

Six separate facts are kept apart (never derive one from another without recording evidence):
  1. physical key identity   KeyMapping.key_id        ('Esc', 'A', ...)
  2. logical LED index       KeyMapping.led_index     (what the engine's Frame is indexed by)
  3. RGB buffer offset       KeyMapping.buffer_offset (byte offset in the device's RGB buffer; URX: 384 bytes). The LED->offset
                             rule belongs to the device (DeviceProfile.translation); the generic profile assumes none.
  4. visual position         DeviceProfile.layout     (layout.py; independent of 2 and 3)
  5. evidence / confidence   KeyMapping.confidence + .evidence
  6. physical confirmation   KeyMapping.physically_confirmed (derived from the confidence, USER-REPORTED where the evidence says so)

A profile may be partial: keys are added only with evidence. This module is hardware-free: it imports no transport, protocol,
recovery or GUI code, and the engine does not import it. It only converts between key colours and engine Frames.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

from ..engine import Frame, check_rgb
from ..models.layer_models import ModelError, check_id, check_name
from .layout import DeviceProfileError, KeyboardLayout, check_key_id

MAX_LEDS = 4096


class Confidence(Enum):
    PHYSICALLY_CONFIRMED = "physically_confirmed"     # the user saw this key change on the keyboard (evidence says how)
    CAPTURE_SUPPORTED = "capture_supported"           # a capture diff shows exactly this triplet changing; key identity from labels
    UNVERIFIED = "unverified"                         # hypothesis only


class BufferTranslation(ABC):
    """How ONE device turns an LED index into a position in its RGB buffer. The generic profile does not assume any relation
    between them: each device supplies its own translation (URX uses LinearRgbTranslation)."""

    @abstractmethod
    def buffer_size(self, led_count: int) -> int: ...

    @abstractmethod
    def offset_for_led(self, led: int, led_count: int) -> int: ...

    @abstractmethod
    def led_for_offset(self, offset: int, led_count: int) -> int | None:
        """LED whose triplet starts exactly at `offset`, or None if `offset` is not the start of an LED."""

    def validate(self, led_count: int) -> None:
        """Raise DeviceProfileError if this translation cannot describe `led_count` LEDs."""


@dataclass(frozen=True)
class LinearRgbTranslation(BufferTranslation):
    """offset = led_index * bytes_per_led (the URX Core75 SE rule: LED index = offset / 3). Not a universal rule."""
    bytes_per_led: int = 3

    def __post_init__(self):
        if type(self.bytes_per_led) is not int or self.bytes_per_led < 1:
            raise DeviceProfileError(f"bytes_per_led must be a positive integer, got {self.bytes_per_led!r}")

    def buffer_size(self, led_count: int) -> int:
        return led_count * self.bytes_per_led

    def offset_for_led(self, led: int, led_count: int) -> int:
        return led * self.bytes_per_led

    def led_for_offset(self, offset: int, led_count: int) -> int | None:
        if offset < 0 or offset % self.bytes_per_led or offset // self.bytes_per_led >= led_count:
            return None
        return offset // self.bytes_per_led


@dataclass(frozen=True)
class TableTranslation(BufferTranslation):
    """A device whose LED order differs from its buffer order: `offsets[led]` is where that LED's triplet starts."""
    offsets: tuple
    size: int
    bytes_per_led: int = 3

    def __post_init__(self):
        offs = tuple(self.offsets)
        if type(self.size) is not int or self.size < 1 or type(self.bytes_per_led) is not int or self.bytes_per_led < 1:
            raise DeviceProfileError("size and bytes_per_led must be positive integers")
        if not offs or any(type(o) is not int or o < 0 or o + self.bytes_per_led > self.size for o in offs):
            raise DeviceProfileError("every table offset must be a non-negative integer that fits inside the buffer")
        ordered = sorted(offs)
        if any(b - a < self.bytes_per_led for a, b in zip(ordered, ordered[1:])):
            raise DeviceProfileError("table offsets must not overlap or repeat")
        object.__setattr__(self, "offsets", offs)

    def validate(self, led_count: int) -> None:
        if len(self.offsets) != led_count:
            raise DeviceProfileError(f"table has {len(self.offsets)} offsets but the device has {led_count} LEDs")

    def buffer_size(self, led_count: int) -> int:
        return self.size

    def offset_for_led(self, led: int, led_count: int) -> int:
        return self.offsets[led]

    def led_for_offset(self, offset: int, led_count: int) -> int | None:
        return self.offsets.index(offset) if offset in self.offsets else None


@dataclass(frozen=True)
class KeyMapping:
    key_id: str
    led_index: int
    buffer_offset: int
    confidence: Confidence
    evidence: str = ""

    def __post_init__(self):
        check_key_id(self.key_id)
        if type(self.led_index) is not int or self.led_index < 0:
            raise DeviceProfileError(f"key {self.key_id!r}: led_index must be a non-negative integer, got {self.led_index!r}")
        if type(self.buffer_offset) is not int or self.buffer_offset < 0:
            raise DeviceProfileError(f"key {self.key_id!r}: buffer_offset must be a non-negative integer, got {self.buffer_offset!r}")
        if not isinstance(self.confidence, Confidence):
            raise DeviceProfileError(f"key {self.key_id!r}: confidence must be a Confidence, got {self.confidence!r}")
        if not isinstance(self.evidence, str):
            raise DeviceProfileError(f"key {self.key_id!r}: evidence must be text")
        if self.confidence is not Confidence.UNVERIFIED and not self.evidence.strip():
            raise DeviceProfileError(f"key {self.key_id!r}: a {self.confidence.value} mapping must record its evidence")

    @property
    def physically_confirmed(self) -> bool:
        return self.confidence is Confidence.PHYSICALLY_CONFIRMED


@dataclass(frozen=True)
class DeviceProfile:
    profile_id: str
    name: str
    led_count: int
    mappings: tuple = ()
    layout: KeyboardLayout | None = None
    translation: BufferTranslation = LinearRgbTranslation()      # LED index -> buffer offset rule of THIS device (default: linear RGB)

    def __post_init__(self):
        try:
            check_id(self.profile_id, "profile_id")
            check_name(self.name, "profile name")
        except ModelError as e:
            raise DeviceProfileError(str(e)) from None
        if type(self.led_count) is not int or not 1 <= self.led_count <= MAX_LEDS:
            raise DeviceProfileError(f"led_count must be an integer 1..{MAX_LEDS}, got {self.led_count!r}")
        if not isinstance(self.translation, BufferTranslation):
            raise DeviceProfileError("translation must be a BufferTranslation")
        self.translation.validate(self.led_count)
        maps = tuple(self.mappings)
        if not all(isinstance(m, KeyMapping) for m in maps):
            raise DeviceProfileError("mappings must be KeyMapping objects")
        keys: dict[str, str] = {}
        leds: dict[int, str] = {}
        offs: dict[int, str] = {}
        for m in maps:
            f = m.key_id.casefold()
            if f in keys:
                raise DeviceProfileError(f"duplicate physical key identity: {m.key_id!r} (and {keys[f]!r})")
            if m.led_index in leds:
                raise DeviceProfileError(f"duplicate LED index {m.led_index}: keys {leds[m.led_index]!r} and {m.key_id!r}")
            if m.buffer_offset in offs:
                raise DeviceProfileError(f"duplicate buffer offset {m.buffer_offset}: keys {offs[m.buffer_offset]!r} and {m.key_id!r}")
            if m.led_index >= self.led_count:
                raise DeviceProfileError(f"key {m.key_id!r}: LED index {m.led_index} is outside 0..{self.led_count - 1}")
            led_at = self.translation.led_for_offset(m.buffer_offset, self.led_count)
            if led_at is None:
                raise DeviceProfileError(f"key {m.key_id!r}: invalid RGB buffer offset {m.buffer_offset} for this device's buffer "
                                         f"({self.buffer_size} bytes)")
            if led_at != m.led_index:
                raise DeviceProfileError(f"key {m.key_id!r}: buffer offset {m.buffer_offset} does not match LED index {m.led_index} "
                                         f"under this device's buffer translation (expected offset "
                                         f"{self.translation.offset_for_led(m.led_index, self.led_count)})")
            keys[f], leds[m.led_index], offs[m.buffer_offset] = m.key_id, m.key_id, m.key_id
        if self.layout is not None:
            if not isinstance(self.layout, KeyboardLayout):
                raise DeviceProfileError("layout must be a KeyboardLayout or None")
            if self.layout.layout_id != self.profile_id:
                raise DeviceProfileError(f"layout id {self.layout.layout_id!r} does not match profile id {self.profile_id!r}")
        object.__setattr__(self, "mappings", maps)

    # --- sizes -------------------------------------------------------------------------------------------------
    @property
    def buffer_size(self) -> int:
        return self.translation.buffer_size(self.led_count)

    # --- lookups ----------------------------------------------------------------------------------------------
    def _find(self, key_id) -> KeyMapping | None:
        if not isinstance(key_id, str):
            return None
        f = key_id.casefold()
        return next((m for m in self.mappings if m.key_id.casefold() == f), None)

    def has_mapping(self, key_id: str) -> bool:
        return self._find(key_id) is not None

    def mapping(self, key_id: str, *, require_confirmed: bool = False) -> KeyMapping:
        """The RGB mapping of a key. Unknown key, known-but-unmapped key and (optionally) unconfirmed key are different errors."""
        m = self._find(key_id)
        if m is None:
            if self.layout is not None and self.layout.has_key(key_id):
                raise DeviceProfileError(f"key {key_id!r} has a position but no RGB mapping yet")
            raise DeviceProfileError(f"unknown key {key_id!r}")
        if require_confirmed and not m.physically_confirmed:
            raise DeviceProfileError(f"key {m.key_id!r} is {m.confidence.value}, not physically confirmed")
        return m

    def led_for_key(self, key_id: str, *, require_confirmed: bool = False) -> int:
        return self.mapping(key_id, require_confirmed=require_confirmed).led_index

    def offset_for_key(self, key_id: str, *, require_confirmed: bool = False) -> int:
        return self.mapping(key_id, require_confirmed=require_confirmed).buffer_offset

    def key_for_led(self, led: int) -> str | None:
        """Key on this LED, or None if no key is mapped to it (an unmapped LED is not an error)."""
        if type(led) is not int or not 0 <= led < self.led_count:
            raise DeviceProfileError(f"LED index {led!r} is outside 0..{self.led_count - 1}")
        return next((m.key_id for m in self.mappings if m.led_index == led), None)

    def key_for_offset(self, offset: int) -> str | None:
        led = self.translation.led_for_offset(offset, self.led_count) if type(offset) is int else None
        if led is None:
            raise DeviceProfileError(f"invalid RGB buffer offset {offset!r}")
        return self.key_for_led(led)

    def keys_with(self, confidence: Confidence) -> tuple:
        return tuple(m.key_id for m in self.mappings if m.confidence is confidence)

    @property
    def confirmed_keys(self) -> tuple:
        return self.keys_with(Confidence.PHYSICALLY_CONFIRMED)

    @property
    def mapped_keys(self) -> tuple:
        return tuple(m.key_id for m in self.mappings)

    def layout_keys_without_mapping(self) -> tuple:
        return () if self.layout is None else tuple(k for k in self.layout.key_ids if not self.has_mapping(k))

    def mapped_keys_without_position(self) -> tuple:
        return tuple(m.key_id for m in self.mappings if self.layout is None or not self.layout.has_key(m.key_id))

    # --- engine integration (pure data conversion; nothing here talks to a device) ------------------------------
    def frame_from_key_colors(self, colors: Mapping, base: Frame | None = None, *, require_confirmed: bool = False) -> Frame:
        """Engine Frame with the given {key_id: (r,g,b)} applied over `base` (default: all black). Unknown or unmapped keys raise."""
        base = Frame.black(self.led_count) if base is None else base
        if not isinstance(base, Frame) or base.led_count != self.led_count:
            raise DeviceProfileError(f"base frame must be a Frame of {self.led_count} LEDs")
        changes = {}
        for key_id, rgb in colors.items():
            m = self.mapping(key_id, require_confirmed=require_confirmed)
            try:
                changes[m.led_index] = check_rgb(rgb)
            except ValueError as e:
                raise DeviceProfileError(f"key {m.key_id!r}: {e}") from None
        return base.with_colors(changes)

    def key_colors_from_frame(self, frame: Frame, *, only_confirmed: bool = False) -> dict:
        """{key_id: (r,g,b)} for every mapped key (or only physically confirmed ones). LEDs without a mapped key are ignored."""
        if not isinstance(frame, Frame) or frame.led_count != self.led_count:
            raise DeviceProfileError(f"frame must have {self.led_count} LEDs")
        return {m.key_id: frame.color(m.led_index) for m in self.mappings if m.physically_confirmed or not only_confirmed}
