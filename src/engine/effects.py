"""Effect foundation. An effect only DESCRIBES how to produce a frame; it never touches the base layer or any device.

`render(t, led_count)` must be a pure function of its arguments and the effect's own (immutable) configuration, so the same
`t` always yields the same frame (deterministic, testable without a keyboard). Only the trivial StaticColor is provided now;
animated effects (breathing, wave, ...) are a later milestone and plug in by subclassing Effect.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from .frame import Frame, Rgb, check_rgb


class Effect(ABC):
    kind: str = "effect"

    @abstractmethod
    def render(self, t: float, led_count: int) -> Frame:
        """Frame for animation time `t` (seconds). Must return exactly `led_count` LEDs."""


@dataclass(frozen=True)
class StaticColor(Effect):
    color: Rgb
    kind = "static"

    def __post_init__(self):
        object.__setattr__(self, "color", check_rgb(self.color))

    def render(self, t: float, led_count: int) -> Frame:
        return Frame.filled(led_count, self.color)
