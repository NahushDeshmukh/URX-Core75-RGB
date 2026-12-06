"""Parsing of user-typed colours (HEX and RGB). Pure functions: no Qt, no hardware. Anything not clearly valid is rejected."""
from __future__ import annotations

import re

_HEX = re.compile(r"#?([0-9A-Fa-f]{6})")
_SEP = re.compile(r"\s*[,\s]\s*")


class ColorInputError(ValueError):
    """The text or numbers are not a valid colour."""


def parse_hex(text) -> tuple:
    """'#RRGGBB' or 'RRGGBB' (any case, surrounding spaces ignored). 3-digit shorthand is rejected on purpose."""
    if not isinstance(text, str) or not _HEX.fullmatch(text.strip()):
        raise ColorInputError(f"not a valid HEX colour (expected #RRGGBB): {text!r}")
    v = text.strip().lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def parse_rgb(r, g, b) -> tuple:
    """Three channel values (ints or digit strings) in 0..255."""
    out = []
    for name, v in (("R", r), ("G", g), ("B", b)):
        if isinstance(v, bool) or isinstance(v, float):
            raise ColorInputError(f"{name} must be a whole number 0..255, got {v!r}")
        if isinstance(v, str):
            s = v.strip()
            if not (s.isascii() and s.isdigit()):
                raise ColorInputError(f"{name} must be a whole number 0..255, got {v!r}")
            v = int(s)
        if not isinstance(v, int) or not 0 <= v <= 255:
            raise ColorInputError(f"{name} must be 0..255, got {v!r}")
        out.append(v)
    return tuple(out)


def parse_color_text(text) -> tuple:
    """HEX ('#RRGGBB' / 'RRGGBB') or three numbers separated by commas or spaces ('255, 0, 128')."""
    if not isinstance(text, str) or not text.strip():
        raise ColorInputError("empty colour")
    t = text.strip()
    parts = [p for p in _SEP.split(t) if p]
    if len(parts) == 3 and all(p.isascii() and p.isdigit() for p in parts) and not _HEX.fullmatch(t):
        return parse_rgb(*parts)
    return parse_hex(t)


def format_hex(rgb) -> str:
    r, g, b = parse_rgb(*rgb)
    return f"#{r:02X}{g:02X}{b:02X}"
