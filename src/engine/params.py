"""Effect metadata (user decision 2026-12-07: "effect registry metadata").

Each effect class describes itself with an `EffectInfo`: display name, which layer controls make sense (palette, speed, direction,
positions) and a declarative list of `ParamSpec`. The GUI builds its properties panel from this, and `validate_config` is the single
place that checks and normalises an effect's settings, so a new effect needs no new validation or GUI code. Pure data; no Qt, no hardware.

Config values are plain JSON values: float/int/bool/str, and colours as '#RRGGBB' strings.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

from .frame import EngineError, Rgb

KINDS = ("float", "int", "bool", "choice", "colour")


@dataclass(frozen=True)
class ParamSpec:
    key: str
    label: str
    kind: str
    default: object
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple = ()
    help: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:
            raise EngineError(f"unknown parameter kind {self.kind!r}")
        if self.kind == "choice" and not self.choices:
            raise EngineError(f"choice parameter {self.key!r} needs choices")
        object.__setattr__(self, "default", self.check(self.default))

    def check(self, value):
        """Validated (and normalised) value, or EngineError naming the parameter."""
        k = self.kind
        if k in ("float", "int"):
            ok_type = type(value) is int if k == "int" else type(value) in (int, float)
            if not ok_type or (k == "float" and not math.isfinite(value)):
                raise EngineError(f"{self.key}: expected {'an integer' if k == 'int' else 'a number'}, got {value!r}")
            if (self.minimum is not None and value < self.minimum) or (self.maximum is not None and value > self.maximum):
                raise EngineError(f"{self.key}: {value!r} is outside {self.minimum}..{self.maximum}")
            return float(value) if k == "float" else value
        if k == "bool":
            if type(value) is not bool:
                raise EngineError(f"{self.key}: expected true or false, got {value!r}")
            return value
        if k == "choice":
            if value not in self.choices:
                raise EngineError(f"{self.key}: {value!r} is not one of {list(self.choices)}")
            return value
        from .colour import hex_to_rgb, rgb_to_hex            # colour parameters are '#RRGGBB' strings
        try:
            return rgb_to_hex(hex_to_rgb(value))
        except EngineError as e:
            raise EngineError(f"{self.key}: {e}") from None


@dataclass(frozen=True)
class EffectInfo:
    type_name: str                       # registry name, also the `effect_type` stored in a scene
    display_name: str
    description: str
    params: tuple = ()                   # ParamSpec, in display order
    uses_palette: bool = False
    min_palette: int = 0                 # fewest palette colours the effect accepts
    uses_speed: bool = False             # animated: the layer's speed/direction controls apply
    uses_direction: bool = False
    uses_positions: bool = False         # spatial: shape depends on LED positions (falls back to LED order without them)
    default_palette: tuple = ()

    def defaults(self) -> dict:
        return {p.key: p.default for p in self.params}


def validate_config(info: EffectInfo, config: Mapping) -> dict:
    """Config with every parameter present (defaults filled in) and valid. Unknown keys are refused, never ignored."""
    if not isinstance(config, Mapping):
        raise EngineError("effect config must be an object")
    known = {p.key for p in info.params}
    unknown = sorted(set(config) - known)
    if unknown:
        raise EngineError(f"{info.type_name}: unknown setting(s) {unknown} (valid: {sorted(known)})")
    return {p.key: p.check(config.get(p.key, p.default)) for p in info.params}


def check_palette(info: EffectInfo, palette) -> tuple[Rgb, ...]:
    from .frame import check_rgb
    pal = tuple(check_rgb(c) for c in palette)
    if len(pal) < info.min_palette:
        raise EngineError(f"{info.type_name} needs at least {info.min_palette} palette colour(s), got {len(pal)}")
    return pal
