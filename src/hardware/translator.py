"""H0: engine Frame -> device RGB buffer, preserving everything this application is not allowed to write.

The Frame covers every LED, but only ELIGIBLE keys (policy AND profile) are copied into the buffer. All other bytes (unmapped LEDs,
capture-supported keys, the 59 never-identified triplets) come from `base`, which must be a FRESH read of the device. Nothing is invented.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..devices import DeviceProfile
from ..engine import Frame
from .eligibility import WritePolicy
from .interfaces import HardwareError
from .verify import check_only_allowed_changed, check_rgb_len, diff_offsets

BYTES_PER_LED = 3


class TranslationError(HardwareError):
    pass


@dataclass(frozen=True)
class TranslationResult:
    buffer: bytes                 # target buffer: base with only eligible triplets replaced
    eligible_leds: tuple          # LEDs this policy may write
    eligible_offsets: frozenset   # every byte offset those LEDs occupy
    changed_offsets: tuple        # bytes that differ from base
    written_leds: tuple           # eligible LEDs whose colour actually changes
    ignored_leds: tuple           # LEDs where the frame wants a different colour than the base but the policy forbids writing

    @property
    def changed(self) -> bool:
        return bool(self.changed_offsets)


class FrameTranslator:
    def __init__(self, profile: DeviceProfile, policy: WritePolicy):
        self.profile = profile
        self.policy = policy
        self._eligible = policy.eligible_mappings(profile)        # validates policy vs profile (raises PolicyError)

    def translate(self, frame: Frame, base: bytes) -> TranslationResult:
        p = self.profile
        if not isinstance(frame, Frame) or frame.led_count != p.led_count:
            raise TranslationError(f"frame must be a Frame of {p.led_count} LEDs")
        check_rgb_len(base, "base buffer")
        if len(base) != p.buffer_size:
            raise TranslationError(f"base buffer has {len(base)} bytes, the profile expects {p.buffer_size}")
        out = bytearray(base)
        offsets: set = set()
        eligible = set()
        for m in self._eligible:
            off = p.translation.offset_for_led(m.led_index, p.led_count)
            out[off: off + BYTES_PER_LED] = bytes(frame.color(m.led_index))
            offsets.update(range(off, off + BYTES_PER_LED))
            eligible.add(m.led_index)
        target = bytes(out)
        check_only_allowed_changed(base, target, offsets)          # defence in depth: unmapped / ineligible bytes are identical
        changed = diff_offsets(base, target)
        ignored = []
        for led in range(p.led_count):
            if led in eligible:
                continue
            off = p.translation.offset_for_led(led, p.led_count)
            if bytes(frame.color(led)) != base[off: off + BYTES_PER_LED]:
                ignored.append(led)
        return TranslationResult(target, tuple(sorted(eligible)), frozenset(offsets), changed,
                                 tuple(sorted({o // BYTES_PER_LED for o in changed})), tuple(ignored))
