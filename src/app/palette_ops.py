"""Palette editing rules, Qt-free: add / remove / move / replace a colour, a sample strip for the preview bar, and a few preset palettes.

Pure functions over tuples of (r, g, b). Each returns a NEW palette or raises PaletteError with a message for the user; nothing is ever
dropped silently. `minimum` comes from the effect registry (EffectInfo.min_palette), `MAX_PALETTE` from the scene model.
Preset names and colours are cosmetic design data, not hardware facts.
"""
from __future__ import annotations

from ..engine import check_rgb
from ..engine.colour import sample_palette
from ..engine.frame import EngineError, Rgb
from ..models.layer_models import MAX_PALETTE


class PaletteError(ValueError):
    """A palette edit was refused; the message says why."""


PRESETS: dict[str, tuple] = {
    "Rainbow": ((255, 0, 0), (255, 255, 0), (0, 255, 0), (0, 255, 255), (0, 0, 255), (255, 0, 255)),
    "Fire": ((255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0)),
    "Ocean": ((0, 40, 120), (0, 120, 255), (0, 255, 255)),
    "Sunset": ((255, 94, 98), (255, 153, 102), (153, 51, 204)),
    "Aurora": ((0, 255, 170), (0, 170, 255), (170, 0, 255)),
    "Red / Blue": ((255, 0, 0), (0, 0, 255)),
    "White": ((255, 255, 255),),
}


def _check(colour) -> Rgb:
    try:
        return check_rgb(colour)
    except EngineError as e:
        raise PaletteError(str(e)) from None


def _index(palette: tuple, i: int) -> int:
    if type(i) is not int or not 0 <= i < len(palette):
        raise PaletteError(f"no colour at position {i!r} (palette has {len(palette)})")
    return i


def add_color(palette: tuple, colour, index: int | None = None) -> tuple:
    if len(palette) >= MAX_PALETTE:
        raise PaletteError(f"a palette holds at most {MAX_PALETTE} colours")
    c, p = _check(colour), list(palette)
    p.insert(len(p) if index is None else index, c)
    return tuple(p)


def remove_color(palette: tuple, index: int, minimum: int = 0) -> tuple:
    _index(palette, index)
    if len(palette) - 1 < minimum:
        raise PaletteError(f"this effect needs at least {minimum} palette colour{'s' if minimum != 1 else ''}")
    return palette[:index] + palette[index + 1:]


def set_color(palette: tuple, index: int, colour) -> tuple:
    _index(palette, index)
    return palette[:index] + (_check(colour),) + palette[index + 1:]


def move_color(palette: tuple, index: int, delta: int) -> tuple:
    _index(palette, index)
    new = index + delta
    if not 0 <= new < len(palette):
        return tuple(palette)                               # already at the end: nothing to do, not an error
    p = list(palette)
    p.insert(new, p.pop(index))
    return tuple(p)


def can_remove(palette: tuple, minimum: int = 0) -> bool:
    return len(palette) > minimum


def can_add(palette: tuple) -> bool:
    return len(palette) < MAX_PALETTE


def preset(name: str) -> tuple:
    try:
        return PRESETS[name]
    except KeyError:
        raise PaletteError(f"unknown palette preset {name!r}") from None


def sample_strip(palette: tuple, n: int) -> list:
    """`n` colours across the palette (first stop to last, evenly), for the preview bar. Empty palette -> []."""
    if not palette or n < 1:
        return []
    return [sample_palette(tuple(palette), i / (n - 1) if n > 1 else 0.0, False) for i in range(n)]
