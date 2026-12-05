"""Immutable 384-byte RGB buffer with read-modify-write helpers."""
from __future__ import annotations

from dataclasses import dataclass

from .protocol import RGB_LEN, ProtocolError

LED_COUNT = RGB_LEN // 3


def parse_hex_color(s: str) -> tuple[int, int, int]:
    s = s.strip().lstrip("#")
    if len(s) != 6 or any(c not in "0123456789abcdefABCDEF" for c in s):
        raise ProtocolError(f"colour must be 6 hex digits (RRGGBB), got {s!r}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


@dataclass(frozen=True)
class RgbBuffer:
    data: bytes

    def __post_init__(self):
        if not isinstance(self.data, bytes) or len(self.data) != RGB_LEN:
            raise ProtocolError(f"RgbBuffer needs exactly {RGB_LEN} bytes")

    def color(self, led: int) -> tuple[int, int, int]:
        self._check(led)
        return tuple(self.data[led * 3: led * 3 + 3])

    def with_color(self, led: int, rgb: tuple[int, int, int]) -> "RgbBuffer":
        """New buffer with ONE triplet replaced; every other byte is preserved."""
        self._check(led)
        if len(rgb) != 3 or any(not 0 <= c <= 255 for c in rgb):
            raise ProtocolError(f"invalid colour {rgb}")
        b = bytearray(self.data)
        b[led * 3: led * 3 + 3] = bytes(rgb)
        return RgbBuffer(bytes(b))

    def changed_leds(self, other: "RgbBuffer") -> list[int]:
        return [i for i in range(LED_COUNT) if self.color(i) != other.color(i)]

    @staticmethod
    def _check(led: int) -> None:
        if not 0 <= led < LED_COUNT:
            raise ProtocolError(f"LED index {led} outside 0..{LED_COUNT - 1}")
