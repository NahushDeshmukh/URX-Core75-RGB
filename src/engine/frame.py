"""RGB frame: the engine's only pixel container. Hardware-free (no protocol, transport or URX knowledge).

A Frame is `led_count` logical LEDs, 3 bytes each (R, G, B), immutable. It deliberately does NOT import `src.rgb_buffer`
(that module imports `src.protocol`); converting a Frame to the URX 384-byte buffer is the device layer's job, later.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

Rgb = tuple[int, int, int]


class EngineError(ValueError):
    """Invalid colour, frame, layer or scene operation."""


def check_rgb(rgb) -> Rgb:
    """Return `rgb` as a tuple of three ints in 0..255 or raise EngineError (bool and float are rejected)."""
    try:
        t = tuple(rgb)
    except TypeError:
        raise EngineError(f"colour must be 3 channels, got {rgb!r}") from None
    if len(t) != 3 or any(type(c) is not int or not 0 <= c <= 255 for c in t):
        raise EngineError(f"colour must be three ints 0..255, got {rgb!r}")
    return t  # type: ignore[return-value]


@dataclass(frozen=True)
class Frame:
    data: bytes

    def __post_init__(self):
        if type(self.data) is not bytes or not self.data or len(self.data) % 3:
            raise EngineError("Frame needs a non-empty bytes object whose length is a multiple of 3")

    # --- construction -----------------------------------------------------------------------------------------
    @classmethod
    def filled(cls, led_count: int, rgb: Rgb) -> "Frame":
        if type(led_count) is not int or led_count < 1:
            raise EngineError(f"led_count must be a positive int, got {led_count!r}")
        return cls(bytes(check_rgb(rgb)) * led_count)

    @classmethod
    def black(cls, led_count: int) -> "Frame":
        return cls.filled(led_count, (0, 0, 0))

    @classmethod
    def from_colors(cls, colors: Iterable[Rgb]) -> "Frame":
        return cls(b"".join(bytes(check_rgb(c)) for c in colors))

    # --- reading ----------------------------------------------------------------------------------------------
    @property
    def led_count(self) -> int:
        return len(self.data) // 3

    def color(self, led: int) -> Rgb:
        self._check(led)
        return tuple(self.data[led * 3: led * 3 + 3])  # type: ignore[return-value]

    def colors(self) -> list[Rgb]:
        return [self.color(i) for i in range(self.led_count)]

    def to_bytes(self) -> bytes:
        return self.data

    # --- non-destructive updates (always a NEW Frame) -----------------------------------------------------------
    def with_color(self, led: int, rgb: Rgb) -> "Frame":
        self._check(led)
        b = bytearray(self.data)
        b[led * 3: led * 3 + 3] = bytes(check_rgb(rgb))
        return Frame(bytes(b))

    def with_colors(self, changes: Mapping[int, Rgb]) -> "Frame":
        b = bytearray(self.data)
        for led, rgb in changes.items():
            self._check(led)
            b[led * 3: led * 3 + 3] = bytes(check_rgb(rgb))
        return Frame(bytes(b))

    def changed_leds(self, other: "Frame") -> list[int]:
        if other.led_count != self.led_count:
            raise EngineError("frames have different LED counts")
        return [i for i in range(self.led_count) if self.color(i) != other.color(i)]

    def _check(self, led: int) -> None:
        if type(led) is not int or not 0 <= led < self.led_count:
            raise EngineError(f"LED index {led!r} outside 0..{self.led_count - 1}")
