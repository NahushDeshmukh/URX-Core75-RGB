"""Animated effects (Step 2a): gradient, wave, breathing, colour cycle. Every one is a pure function of its immutable settings and the
RenderContext (phase, positions, settings); none stores time. Defaults below are design choices, not hardware facts.

Geometry: `positions` are normalised to 0..1, y pointing DOWN (screen convention). A direction angle of 0 degrees runs left -> right,
90 degrees top -> bottom. The projection `s` of a position onto that direction is scaled so it spans exactly 0..1 across the unit square.
Without positions the effect falls back to LED INDEX order (s = i / (n-1)); a single LED whose position is unknown gets coverage 0
(the effect does not paint what it cannot place). Unmapped keys never reach an effect at all: they have no LED.

Direction: the layer's direction is applied by the compositor as the sign of the phase advance, never inside an effect.

Reactive (Step 2d) is the exception to "animate from phase": it animates from SIMULATED KEY EVENTS (ctx.events, press times on the
animation clock) and ctx.t. See `Reactive`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .colour import quantise_unit, rainbow, sample_palette
from .effects import CoverageEffect, EffectOutput
from .frame import Frame
from .params import EffectInfo, ParamSpec, check_palette, validate_config
from .runtime import RenderContext

_ANGLE = ParamSpec("angle", "Angle (degrees)", "float", 0.0, 0.0, 360.0, 5.0, help="0 = left to right, 90 = top to bottom")


def projections(ctx: RenderContext, angle_deg: float) -> list:
    """Per LED: position along the direction `angle_deg` in 0..1, or None where the LED has no position."""
    n = ctx.led_count
    if ctx.positions is None:
        return [i / (n - 1) if n > 1 else 0.5 for i in range(n)]
    a = math.radians(angle_deg)
    c, s = round(math.cos(a), 12), round(math.sin(a), 12)       # snap cos(90 deg) = 6e-17 to 0: no tie-breaking noise
    span = abs(c) + abs(s)
    out = []
    for p in ctx.positions:
        out.append(None if p is None else min(1.0, max(0.0, 0.5 + ((p[0] - 0.5) * c + (p[1] - 0.5) * s) / span)))
    return out


def _from_colours(colours: list, alphas: list) -> EffectOutput:
    return EffectOutput(Frame.from_colors(colours), bytes(alphas))


class _PaletteEffect(CoverageEffect):
    """Shared construction: palette + validated config, built by `create`."""

    @classmethod
    def create(cls, palette=(), config=None):
        pal = check_palette(cls.info, palette if palette else cls.info.default_palette)
        return cls(pal, **validate_config(cls.info, config or {}))


@dataclass(frozen=True)
class Gradient(_PaletteEffect):
    """Static colour gradient along an angle: palette stops evenly spaced from s = 0 to s = 1. Ignores phase (it does not move)."""
    palette: tuple
    angle: float = 0.0
    kind = "gradient"
    info = EffectInfo("gradient", "Colour gradient", "A fixed colour gradient across the keyboard.", (_ANGLE,),
                      uses_palette=True, min_palette=1, uses_positions=True,
                      default_palette=((255, 0, 0), (0, 0, 255)))

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        cols, alp = [], []
        for s in projections(ctx, self.angle):
            cols.append((0, 0, 0) if s is None else sample_palette(self.palette, s, False, ctx.settings.interpolation))
            alp.append(0 if s is None else 255)
        return _from_colours(cols, alp)


@dataclass(frozen=True)
class Wave(_PaletteEffect):
    """The palette wrapped into a cycle (last colour blends into the first) that scrolls with the phase.
    colour = palette(fract(s / wavelength - phase)): positive phase moves the pattern towards larger s (forward)."""
    palette: tuple
    angle: float = 0.0
    wavelength: float = 1.0
    kind = "wave"
    info = EffectInfo("wave", "Gradient wave", "The palette scrolling across the keyboard.",
                      (_ANGLE, ParamSpec("wavelength", "Wavelength", "float", 1.0, 0.1, 8.0, 0.1,
                                         help="Length of one palette cycle in keyboard widths")),
                      uses_palette=True, min_palette=1, uses_speed=True, uses_direction=True, uses_positions=True,
                      default_palette=((255, 0, 0), (0, 255, 0), (0, 0, 255)))

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        cols, alp = [], []
        for s in projections(ctx, self.angle):
            if s is None:
                cols.append((0, 0, 0))
                alp.append(0)
            else:
                cols.append(sample_palette(self.palette, s / self.wavelength - ctx.phase, True, ctx.settings.interpolation))
                alp.append(255)
        return _from_colours(cols, alp)


@dataclass(frozen=True)
class Breathing(_PaletteEffect):
    """Uniform fade of one palette colour. The COLOUR stays full; the fade is per-LED COVERAGE, so at the trough the layer is
    transparent and the colours below show through (nothing is darkened to black).
    level = min_level + (1 - min_level) * (0.5 + 0.5 * cos(2 pi phase)): phase 0 = peak, half-integer phases = trough.
    step_palette: the colour advances to the next palette entry at each trough (index floor(phase + 0.5) mod n)."""
    palette: tuple
    min_level: float = 0.0
    step_palette: bool = False
    kind = "breathing"
    info = EffectInfo("breathing", "Breathing", "Every key fades in and out together.",
                      (ParamSpec("min_level", "Minimum level", "float", 0.0, 0.0, 1.0, 0.05),
                       ParamSpec("step_palette", "Next colour each breath", "bool", False)),
                      uses_palette=True, min_palette=1, uses_speed=True, uses_direction=True,
                      default_palette=((0, 170, 255),))

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        level = self.min_level + (1.0 - self.min_level) * (0.5 + 0.5 * math.cos(2 * math.pi * ctx.phase))
        idx = math.floor(ctx.phase + 0.5) % len(self.palette) if self.step_palette else 0
        n = ctx.led_count
        return EffectOutput(Frame.filled(n, self.palette[idx]), bytes([quantise_unit(level)]) * n)


@dataclass(frozen=True)
class ColourCycle(_PaletteEffect):
    """The palette (empty = hue wheel) cycling over time. colour = palette(fract(phase + spread * s)).
    spread = 0: every key shows the same colour; spread > 0: keys are offset along `angle` (spread = cycles across the keyboard)."""
    palette: tuple = ()
    spread: float = 0.0
    angle: float = 0.0
    kind = "colour_cycle"
    info = EffectInfo("colour_cycle", "Colour cycle", "All keys cycle through the palette (or the rainbow).",
                      (ParamSpec("spread", "Spread", "float", 0.0, 0.0, 8.0, 0.1, help="0 = all keys alike"), _ANGLE),
                      uses_palette=True, min_palette=0, uses_speed=True, uses_direction=True, uses_positions=True,
                      default_palette=())

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        cols, alp = [], []
        for s in projections(ctx, self.angle):
            if s is None:
                cols.append((0, 0, 0))
                alp.append(0)
                continue
            pos = ctx.phase + self.spread * s
            cols.append(sample_palette(self.palette, pos, True, ctx.settings.interpolation) if self.palette else rainbow(pos))
            alp.append(255)
        return _from_colours(cols, alp)


DECAYS = ("linear", "exponential", "ease_out")
COLOUR_MODES = ("fixed", "step")
_EXP_K = 4.0
_EXP_FLOOR = math.exp(-_EXP_K)


def decay_level(kind: str, a: float) -> float:
    """Remaining brightness 0..1 at normalised age `a` = age / fade (a = 0 gives 1.0, a >= 1 gives 0.0, always non-increasing).
    linear: 1 - a.  ease_out: (1 - a)^2 (drops fast, long soft tail).  exponential: (e^-4a - e^-4) / (1 - e^-4) (reaches 0 at a = 1)."""
    if a >= 1.0:
        return 0.0
    a = max(0.0, a)
    if kind == "linear":
        return 1.0 - a
    if kind == "ease_out":
        return (1.0 - a) ** 2
    return (math.exp(-_EXP_K * a) - _EXP_FLOOR) / (1.0 - _EXP_FLOOR)


@dataclass(frozen=True)
class Reactive(_PaletteEffect):
    """A simulated key press lights its key and fades out; transparent everywhere else (so the base colours below show through).
    PREVIEW SIMULATION: the events come from clicks in the preview, never from a real keyboard.

    For one event, age = ctx.t - event.t (animation seconds; events in the future are ignored) and a = age / fade_seconds.
    The key itself gets coverage decay_level(decay, a). With trail_radius > 0 every other LED within that many KEY UNITS of the pressed key
    (distance between key centres, measured with ctx.extent) gets the same coverage times (1 - distance / trail_radius): a ripple that
    is dimmer further out and fades with the press. Several events: each LED takes the event that gives it the HIGHEST coverage (ties:
    the newest); coverages never add up, so overlapping presses cannot overflow. The colour is that event's colour: palette[0] when
    colour_mode is 'fixed', or palette[seq mod n] ('step': each press takes the next palette colour).
    Who may react (ctx.mask, ctx.positions): an event on an LED OUTSIDE the layer's mask is ignored (it neither lights nor trails), and a trail
    only reaches LEDs that are inside the mask and have a position. When positions are supplied, an LED without a position is an unmapped
    key: it never starts an event and never receives a trail. (Without positions at all there is no notion of mapping and only the mask applies.)
    The saved layer holds only these settings; events are runtime state."""
    palette: tuple
    fade_seconds: float = 1.0
    decay: str = "linear"
    trail_radius: float = 0.0
    colour_mode: str = "fixed"
    kind = "reactive"
    info = EffectInfo("reactive", "Key press flash (simulated)",
                      "Simulated key presses flash and fade out. Preview only: no real key input is read.",
                      (ParamSpec("fade_seconds", "Fade time (s)", "float", 1.0, 0.05, 10.0, 0.05,
                                 help="How long a press lasts, in preview seconds"),
                       ParamSpec("decay", "Decay curve", "choice", "linear", choices=DECAYS),
                       ParamSpec("trail_radius", "Trail radius (keys)", "float", 0.0, 0.0, 8.0, 0.25,
                                 help="0 = only the pressed key; larger lights neighbouring keys, dimmer with distance"),
                       ParamSpec("colour_mode", "Colour per press", "choice", "fixed", choices=COLOUR_MODES,
                                 help="fixed = first palette colour; step = the next palette colour on every press")),
                      uses_palette=True, min_palette=1, uses_positions=True, default_palette=((255, 255, 255),))

    def render_rgba(self, ctx: RenderContext) -> EffectOutput:
        n = ctx.led_count
        best = [0.0] * n                                   # strongest coverage per LED, and the event that gave it
        src: list = [None] * n
        trail = self.trail_radius > 0 and ctx.positions is not None
        w, h = ctx.extent
        mask = ctx.mask
        for ev in ctx.events:                              # oldest first, so a tie goes to the newer event (>=)
            if ev.led >= n or (mask is not None and ev.led not in mask):
                continue                                   # outside the frame or outside this layer's mask: the press is ignored
            if ctx.positions is not None and ctx.positions[ev.led] is None:
                continue                                   # an unmapped key never starts a flash
            age = ctx.t - ev.t
            if age < 0:
                continue
            level = decay_level(self.decay, age / self.fade_seconds)
            if level <= 0.0:
                continue
            if level >= best[ev.led]:
                best[ev.led], src[ev.led] = level, ev
            if trail:
                centre = ctx.positions[ev.led]
                if centre is None:
                    continue
                cx, cy = centre
                r = self.trail_radius
                for i, p in enumerate(ctx.positions):
                    if p is None or i == ev.led or (mask is not None and i not in mask):
                        continue
                    dx, dy = (p[0] - cx) * w, (p[1] - cy) * h
                    if dx >= r or -dx >= r or dy >= r or -dy >= r:        # cheap bounding-box test before the square root
                        continue
                    d = math.hypot(dx, dy)
                    if d >= r:
                        continue
                    c = level * (1.0 - d / self.trail_radius)
                    if c > 0.0 and c >= best[i]:
                        best[i], src[i] = c, ev
        cols, alp = [], []
        m = len(self.palette)
        for i in range(n):
            ev = src[i]
            if ev is None:
                cols.append((0, 0, 0))
                alp.append(0)
            else:
                cols.append(self.palette[ev.seq % m if self.colour_mode == "step" else 0])
                alp.append(quantise_unit(best[i]))
        return _from_colours(cols, alp)
