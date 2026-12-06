"""Blend modes. Pure integer arithmetic: the same inputs always give the same bytes on every platform.

Notation per channel: u = colour already in the frame (under), s = layer colour (source), all 0..255.
`a` = opacity quantised to 0..255 (see `quantise_opacity`).

  REPLACE   result = s                      opaque by definition: opacity is IGNORED (user decision 2026-12-05). Use ALPHA for
                                            partial transparency. The future GUI must disable the opacity control for REPLACE.
  ALPHA     blended = s                     then mixed with `u` by opacity.
  ADDITIVE  blended = min(255, u + s)       then mixed by opacity.
  MULTIPLY  blended = round(u * s / 255)    then mixed by opacity.
  SCREEN    blended = 255 - round((255-u)(255-s)/255), then mixed by opacity.
  mix(u, b, a) = (u*(255-a) + b*a + 127) // 255      (a=0 -> u exactly, a=255 -> b exactly)

PER-LED COVERAGE (user decision D1, 2026-12-07). Three independent things, never to be confused:
  blend mode  = HOW the effect colour combines with the colour below (REPLACE, ALPHA, ADDITIVE, MULTIPLY, SCREEN)
  opacity     = ONE number per layer (the slider), quantised to 0..255 (`oq`)
  coverage    = ONE number per LED chosen by the effect, 0..255 (`c`): how much of THIS pixel the effect claims
              (255 = all of it, 0 = none; effects without coverage use 255 everywhere)
Exact per-pixel order used by `composite_pixel` (and so by the compositor), after the layer mask has admitted the LED:
  1. B = blended(mode, u, s)                       (REPLACE: B = s)
  2. weight w = c                                   for REPLACE   (the opacity slider is ignored, coverage still mixes)
              w = (oq * c + 127) // 255             for every other mode (opacity and coverage multiply)
  3. result = mix(u, B, w)
So c = 0 leaves the pixel untouched in every mode; c = 255 gives the pre-coverage behaviour exactly (blend_pixel is
composite_pixel with c = 255); REPLACE with 0 < c < 255 is an interpolation between the colour below and the effect colour.
"""
from __future__ import annotations

from enum import Enum

from .frame import EngineError, Rgb


class BlendMode(str, Enum):
    REPLACE = "replace"
    ALPHA = "alpha"
    ADDITIVE = "additive"
    MULTIPLY = "multiply"
    SCREEN = "screen"


def quantise_opacity(opacity) -> int:
    """float/int in [0, 1] -> int 0..255 (round half up). Raises EngineError otherwise (bool and NaN rejected)."""
    if type(opacity) not in (int, float) or not 0.0 <= opacity <= 1.0:   # NaN fails the comparison
        raise EngineError(f"opacity must be a number in 0..1, got {opacity!r}")
    return int(opacity * 255 + 0.5)


def _mix(u: int, b: int, a: int) -> int:
    return (u * (255 - a) + b * a + 127) // 255


mix_channel = _mix            # public name for the colour helpers (same function)


def _blended(mode: BlendMode, u: int, s: int) -> int:
    if mode is BlendMode.REPLACE or mode is BlendMode.ALPHA:
        return s
    if mode is BlendMode.ADDITIVE:
        return min(255, u + s)
    if mode is BlendMode.MULTIPLY:
        return (u * s + 127) // 255
    if mode is BlendMode.SCREEN:
        return 255 - ((255 - u) * (255 - s) + 127) // 255
    raise EngineError(f"unknown blend mode {mode!r}")


def blend_pixel(mode: BlendMode, under: Rgb, src: Rgb, opacity_q: int) -> Rgb:
    """Blend one LED. `opacity_q` is the quantised 0..255 opacity."""
    mode = BlendMode(mode)
    if mode is BlendMode.REPLACE:
        return src
    return tuple(_mix(u, _blended(mode, u, s), opacity_q) for u, s in zip(under, src))  # type: ignore[return-value]


def composite_pixel(mode: BlendMode, under: Rgb, src: Rgb, opacity_q: int, coverage_q: int = 255) -> Rgb:
    """Blend one LED with per-LED coverage; the exact order is in the module docstring. Both `*_q` are ints 0..255."""
    mode = BlendMode(mode)
    for name, q in (("opacity_q", opacity_q), ("coverage_q", coverage_q)):
        if type(q) is not int or not 0 <= q <= 255:
            raise EngineError(f"{name} must be an int 0..255, got {q!r}")
    w = coverage_q if mode is BlendMode.REPLACE else (opacity_q * coverage_q + 127) // 255
    return tuple(_mix(u, _blended(mode, u, s), w) for u, s in zip(under, src))  # type: ignore[return-value]
