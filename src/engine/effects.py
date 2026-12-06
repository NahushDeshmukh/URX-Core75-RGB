"""Effect foundation. An effect only DESCRIBES how to produce a frame; it never touches the base layer or any device.

Two entry points:
  `render(t, led_count) -> Frame`       the original, opaque form (every pixel full coverage). Existing effects implement only this.
  `render_rgba(ctx) -> EffectOutput`    the full form: colours + optional per-LED COVERAGE (see blend.py), given a RenderContext
                                        (phase in cycles, LED positions, simulated events, settings). The default delegates to
                                        `render`, so old effects keep working unchanged.
Both must be pure: the same arguments and the effect's own immutable configuration always give the same output.
Animated effects subclass `CoverageEffect` and implement only `render_rgba`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from .frame import EngineError, Frame, Rgb, check_rgb
from .params import EffectInfo, ParamSpec, validate_config
from .runtime import RenderContext


@dataclass(frozen=True)
class EffectOutput:
    """An effect's frame plus optional per-LED coverage (bytes, one 0..255 value per LED; None = 255 everywhere)."""
    frame: Frame
    alpha: bytes | None = None

    def __post_init__(self):
        if self.alpha is not None:
            if type(self.alpha) is not bytes:
                raise EngineError("coverage must be a bytes object with one value per LED")
            if isinstance(self.frame, Frame) and len(self.alpha) != self.frame.led_count:
                raise EngineError("coverage length differs from the frame's LED count")


class Effect(ABC):
    kind: str = "effect"
    info: EffectInfo | None = None             # metadata for registry/GUI; effects defined in tests may omit it

    @abstractmethod
    def render(self, t: float, led_count: int) -> Frame:
        """Frame for animation time `t` (seconds). Must return exactly `led_count` LEDs."""

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        return EffectOutput(self.render(ctx.t, ctx.led_count))


class CoverageEffect(Effect):
    """Base for effects written against the render context. `render` gives the opaque colours for a simple (t, led_count) call."""

    @abstractmethod
    def render_rgba(self, ctx: RenderContext) -> EffectOutput: ...

    def render(self, t: float, led_count: int) -> Frame:
        return self.render_rgba(RenderContext.simple(t, led_count)).frame


@dataclass(frozen=True)
class StaticColor(Effect):
    color: Rgb
    kind = "static"
    info = EffectInfo("static", "Static colour", "One colour on every key.",
                      (ParamSpec("color", "Colour", "colour", "#FFFFFF"),))

    def __post_init__(self):
        object.__setattr__(self, "color", check_rgb(self.color))

    def render(self, t: float, led_count: int) -> Frame:
        return Frame.filled(led_count, self.color)

    @classmethod
    def create(cls, palette=(), config=None) -> "StaticColor":
        from .colour import hex_to_rgb
        return cls(hex_to_rgb(validate_config(cls.info, config or {})["color"]))
