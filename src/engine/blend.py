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


def _blended(mode: BlendMode, u: int, s: int) -> int:
    if mode is BlendMode.ALPHA:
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
