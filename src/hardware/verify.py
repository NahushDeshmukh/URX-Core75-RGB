"""H0: pure verification functions over byte buffers (no device, no I/O)."""
from __future__ import annotations

from dataclasses import dataclass

from ..protocol import RGB_LEN
from .interfaces import HardwareError


class VerificationError(HardwareError):
    """A buffer failed a safety check."""


def check_rgb_len(buf, what: str = "buffer") -> None:
    if type(buf) is not bytes or len(buf) != RGB_LEN:
        raise VerificationError(f"{what} must be {RGB_LEN} bytes")


def diff_offsets(a: bytes, b: bytes) -> tuple:
    if len(a) != len(b):
        raise VerificationError(f"buffers differ in length ({len(a)} vs {len(b)})")
    return tuple(i for i in range(len(a)) if a[i] != b[i])


def diff_leds(a: bytes, b: bytes, bytes_per_led: int = 3) -> tuple:
    return tuple(sorted({o // bytes_per_led for o in diff_offsets(a, b)}))


def check_only_allowed_changed(before: bytes, after: bytes, allowed_offsets) -> None:
    """Every byte outside `allowed_offsets` must be identical (this is how unmapped / ineligible LEDs stay untouched)."""
    allowed = set(allowed_offsets)
    stray = [o for o in diff_offsets(before, after) if o not in allowed]
    if stray:
        raise VerificationError(f"bytes outside the allowed set would change: offsets {stray[:8]}{'...' if len(stray) > 8 else ''}")


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    mismatched_offsets: tuple = ()
    detail: str = ""

    @property
    def mismatched_leds(self) -> tuple:
        return tuple(sorted({o // 3 for o in self.mismatched_offsets}))


def verify_readback(expected: bytes, actual: bytes) -> VerificationResult:
    """Whole-buffer, byte-for-byte comparison of a fresh read-back with the target. An acknowledgement is never an input here."""
    check_rgb_len(expected, "expected buffer")
    if type(actual) is not bytes or len(actual) != RGB_LEN:
        return VerificationResult(False, (), f"read-back is not {RGB_LEN} bytes")
    bad = diff_offsets(expected, actual)
    return VerificationResult(not bad, bad, "" if not bad else f"{len(bad)} byte(s) differ across {len({o // 3 for o in bad})} LED(s)")


def settings_unchanged(before: bytes, after: bytes) -> bool:
    """The 64-byte settings block must be the same before and after an RGB write (this layer never writes it)."""
    return type(before) is bytes and type(after) is bytes and before == after
