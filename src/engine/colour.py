"""Colour helpers shared by the effects. Pure integer arithmetic where it matters, so the same inputs give the same bytes everywhere.

Interpolation is integer sRGB (user decision D4, 2026-12-07): each channel is mixed as (a*(255-f) + b*f + 127) // 255 with f the
fraction quantised to 0..255 (round half up). `InterpolationMode` exists so another mode can be added later without touching effects;
only SRGB_INTEGER is implemented. Nothing here knows about hardware.
"""
from __future__ import annotations

import math
import re
from enum import Enum

from .blend import mix_channel
from .frame import EngineError, Rgb, check_rgb

_HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}")


class InterpolationMode(str, Enum):
    SRGB_INTEGER = "srgb_integer"


def hex_to_rgb(value) -> Rgb:
    if not isinstance(value, str) or not _HEX_RE.fullmatch(value):
        raise EngineError(f"colour must be a '#RRGGBB' hex string, got {value!r}")
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def rgb_to_hex(rgb: Rgb) -> str:
    return "#%02X%02X%02X" % check_rgb(rgb)


def fract(x: float) -> float:
    """Fractional part in [0, 1), also for negative x (fract(-0.25) == 0.75)."""
    return x - math.floor(x)


def quantise_unit(x: float) -> int:
    """float -> int 0..255, clamped to [0, 1] first, round half up. NaN is an error (it would silently become 0 otherwise)."""
    if type(x) not in (int, float) or math.isnan(x):
        raise EngineError(f"expected a number, got {x!r}")
    return int(min(1.0, max(0.0, x)) * 255 + 0.5)


def lerp_rgb(a: Rgb, b: Rgb, f_q: int, mode: InterpolationMode = InterpolationMode.SRGB_INTEGER) -> Rgb:
    """Mix colour `a` towards `b` by f_q/255 (f_q = 0 gives `a` exactly, 255 gives `b` exactly)."""
    try:
        supported = InterpolationMode(mode) is InterpolationMode.SRGB_INTEGER
    except ValueError:
        supported = False
    if not supported:
        raise EngineError(f"unsupported interpolation mode {mode!r}")
    return tuple(mix_channel(x, y, f_q) for x, y in zip(a, b))  # type: ignore[return-value]


def sample_palette(palette: tuple, pos: float, cyclic: bool, mode: InterpolationMode = InterpolationMode.SRGB_INTEGER) -> Rgb:
    """Colour of an evenly spaced palette at position `pos`.

    non-cyclic: pos is clamped to 0..1, stop k sits at k/(n-1) (a 1-colour palette is that colour).
    cyclic:     pos wraps (fract), stop k sits at k/n and the last stop blends back into the first.
    """
    n = len(palette)
    if n == 0:
        raise EngineError("cannot sample an empty palette")
    if n == 1:
        return palette[0]
    if cyclic:
        scaled = fract(pos) * n
        i = int(scaled)
        return lerp_rgb(palette[i % n], palette[(i + 1) % n], quantise_unit(scaled - i), mode)
    scaled = min(1.0, max(0.0, pos)) * (n - 1)
    i = min(int(scaled), n - 2)
    return lerp_rgb(palette[i], palette[i + 1], quantise_unit(scaled - i), mode)


def rainbow(pos: float) -> Rgb:
    """Fully saturated hue wheel, integer arithmetic. pos wraps; 0 = red, 1/3 = green, 2/3 = blue."""
    h = fract(pos) * 6
    i = int(h)
    f = quantise_unit(h - i)
    q = 255 - f
    return ((255, f, 0), (q, 255, 0), (0, 255, f), (0, q, 255), (f, 0, 255), (255, 0, q))[i % 6]
