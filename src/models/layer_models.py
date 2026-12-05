"""Scene building blocks: colour/ID helpers, the effect-type registry, LayerModel and BaseLayerModel.

Pure data + validation. No GUI, no hardware: imports only the engine (never protocol, transport, recovery or rgb_buffer).
Everything is immutable; every edit returns a NEW object, so editing the base never touches effect settings and vice versa.

Effect types are DATA, not code: a layer stores `effect_type` (a registry name) and an extensible `config` dict. Only the effect
types registered here can be saved or loaded. Today that is `static` (the engine's StaticColor). A future effect registers itself with
`register_effect_type(...)`, brings its own config validation, and needs no change to the scene format.
"""
from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from ..engine import BlendMode, Effect, EffectLayer, EngineError, Frame, Rgb, StaticColor, check_rgb, quantise_opacity


class ModelError(ValueError):
    """Invalid scene data. The message says which field and why."""


# ------------------------------------------------------------------ helpers
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
_HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}")
MAX_NAME = 100
MAX_PALETTE = 64
MAX_LED_COUNT = 4096
DIRECTIONS = ("forward", "reverse")


def check_id(value, what: str = "id") -> str:
    """IDs double as file names: 1-64 chars of letters, digits, '_' and '-', starting with a letter or digit (no paths, no dots)."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ModelError(f"{what} must be 1-64 characters of letters, digits, '_' or '-' (starting with a letter or digit), got {value!r}")
    if value.lower() in _RESERVED:
        raise ModelError(f"{what} {value!r} is a reserved Windows device name")
    return value


def check_name(value, what: str = "name") -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_NAME or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ModelError(f"{what} must be 1-{MAX_NAME} printable characters, got {value!r}")
    return value


def rgb_to_hex(rgb: Rgb) -> str:
    return "#%02X%02X%02X" % check_rgb(rgb)


def hex_to_rgb(value, what: str = "colour") -> Rgb:
    if not isinstance(value, str) or not _HEX_RE.fullmatch(value):
        raise ModelError(f"{what} must be a '#RRGGBB' hex string, got {value!r}")
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def _rgb(value, what: str) -> Rgb:
    """Accept an (r, g, b) tuple/list of ints 0..255 or a '#RRGGBB' string."""
    if isinstance(value, str):
        return hex_to_rgb(value, what)
    try:
        return check_rgb(value)
    except EngineError as e:
        raise ModelError(f"{what}: {e}") from None


def _number(value, what: str, lo: float, hi: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not lo <= value <= hi:
        raise ModelError(f"{what} must be a number in {lo}..{hi}, got {value!r}")
    return float(value) if type(value) is float else value


def _json_dict(value, what: str) -> dict:
    if not isinstance(value, Mapping):
        raise ModelError(f"{what} must be an object")
    try:
        copy_ = json.loads(json.dumps(value, allow_nan=False))      # deep copy that proves it is plain JSON
    except (TypeError, ValueError) as e:
        raise ModelError(f"{what} must contain only JSON values: {e}") from None
    return copy_


# ------------------------------------------------------------------ effect-type registry
@dataclass(frozen=True)
class EffectTypeSpec:
    name: str
    prepare: Callable[[dict], dict]            # validate + normalise the config, return it (raise ModelError if invalid)
    build: Callable[["LayerModel"], Effect]    # engine Effect for a layer of this type


_REGISTRY: dict[str, EffectTypeSpec] = {}


def register_effect_type(spec: EffectTypeSpec) -> None:
    check_id(spec.name, "effect type")
    if spec.name in _REGISTRY:
        raise ModelError(f"effect type {spec.name!r} is already registered")
    _REGISTRY[spec.name] = spec


def supported_effect_types() -> list[str]:
    return sorted(_REGISTRY)


def _static_prepare(config: dict) -> dict:
    if set(config) != {"color"}:
        raise ModelError(f"static effect config must be exactly {{'color': '#RRGGBB'}}, got keys {sorted(config)}")
    return {"color": rgb_to_hex(hex_to_rgb(config["color"], "config.color"))}


register_effect_type(EffectTypeSpec("static", _static_prepare, lambda layer: StaticColor(hex_to_rgb(layer.config["color"]))))


# ------------------------------------------------------------------ effect layer model
@dataclass(frozen=True)
class LayerModel:
    layer_id: str
    name: str
    effect_type: str
    enabled: bool = True
    blend_mode: BlendMode = BlendMode.ALPHA
    opacity: float = 1.0
    palette: tuple = ()                 # colours the effect may use (ignored by `static`; used by future effects)
    speed: float = 1.0                  # future animated effects; 0 = no motion
    direction: str = "forward"          # future animated effects: one of DIRECTIONS
    mask: tuple | None = None           # sorted LED indices, None = every LED
    config: dict = field(default_factory=dict)    # effect-specific settings, validated by the effect type; treat as read-only

    def __post_init__(self):
        s = object.__setattr__
        check_id(self.layer_id, "layer_id")
        check_name(self.name, "layer name")
        if self.effect_type not in _REGISTRY:
            raise ModelError(f"unsupported effect type {self.effect_type!r} (supported: {', '.join(supported_effect_types())})")
        if type(self.enabled) is not bool:
            raise ModelError(f"enabled must be true or false, got {self.enabled!r}")
        try:
            s(self, "blend_mode", BlendMode(self.blend_mode))
        except ValueError:
            raise ModelError(f"unknown blend mode {self.blend_mode!r} (valid: {', '.join(m.value for m in BlendMode)})") from None
        try:
            quantise_opacity(self.opacity)
        except EngineError as e:
            raise ModelError(str(e)) from None
        s(self, "speed", _number(self.speed, "speed", 0, 100))
        if self.direction not in DIRECTIONS:
            raise ModelError(f"direction must be one of {DIRECTIONS}, got {self.direction!r}")
        pal = tuple(_rgb(c, f"palette[{i}]") for i, c in enumerate(self.palette))
        if len(pal) > MAX_PALETTE:
            raise ModelError(f"palette has more than {MAX_PALETTE} colours")
        s(self, "palette", pal)
        if self.mask is not None:
            if isinstance(self.mask, (str, bytes)) or not hasattr(self.mask, "__iter__"):
                raise ModelError("mask must be a list of LED indices or null")
            m = list(self.mask)
            if any(type(i) is not int or i < 0 for i in m):
                raise ModelError(f"mask must contain non-negative integer LED indices, got {m!r}")
            if len(set(m)) != len(m):
                raise ModelError("mask contains duplicate LED indices")
            s(self, "mask", tuple(sorted(m)))
        s(self, "config", _REGISTRY[self.effect_type].prepare(_json_dict(self.config, "config")))

    def changed(self, **changes) -> "LayerModel":
        if "layer_id" in changes:
            raise ModelError("layer_id is immutable")
        return replace(self, **changes)

    def to_engine(self, led_count: int) -> EffectLayer:
        """The engine layer for this model (the compositor never sees models, only engine objects)."""
        return EffectLayer(self.layer_id, self.name, _REGISTRY[self.effect_type].build(self), self.enabled, self.opacity,
                           self.blend_mode, None if self.mask is None else frozenset(self.mask))


# ------------------------------------------------------------------ base layer model
@dataclass(frozen=True)
class BaseLayerModel:
    """Per-key colours: every LED has a colour; LEDs nobody assigned show `default_color`.

    `colors` keeps the explicitly assigned LEDs (sparse). Stored as a sorted tuple of (led, (r, g, b)); a dict is accepted too."""
    led_count: int
    default_color: Rgb = (0, 0, 0)
    colors: tuple = ()

    def __post_init__(self):
        s = object.__setattr__
        if type(self.led_count) is not int or not 1 <= self.led_count <= MAX_LED_COUNT:
            raise ModelError(f"led_count must be an integer 1..{MAX_LED_COUNT}, got {self.led_count!r}")
        s(self, "default_color", _rgb(self.default_color, "default_color"))
        items = self.colors.items() if isinstance(self.colors, Mapping) else self.colors
        out: dict[int, Rgb] = {}
        for led, c in items:
            if type(led) is not int or not 0 <= led < self.led_count:
                raise ModelError(f"base colour for LED {led!r}: index must be an integer in 0..{self.led_count - 1}")
            if led in out:
                raise ModelError(f"LED {led} is assigned twice")
            out[led] = _rgb(c, f"colors[{led}]")
        s(self, "colors", tuple(sorted(out.items())))

    def _map(self) -> dict[int, Rgb]:
        return dict(self.colors)

    def is_assigned(self, led: int) -> bool:
        return led in self._map()

    def color(self, led: int) -> Rgb:
        if type(led) is not int or not 0 <= led < self.led_count:
            raise ModelError(f"LED index {led!r} outside 0..{self.led_count - 1}")
        return self._map().get(led, self.default_color)

    def with_color(self, led: int, rgb) -> "BaseLayerModel":
        self.color(led)                                           # range check
        m = self._map()
        m[led] = _rgb(rgb, "colour")
        return replace(self, colors=m)

    def unassign(self, led: int) -> "BaseLayerModel":
        m = self._map()
        m.pop(led, None)
        return replace(self, colors=m)

    def with_default(self, rgb) -> "BaseLayerModel":
        """Changes only the LEDs nobody assigned; assigned LEDs keep their colour."""
        return replace(self, default_color=_rgb(rgb, "default_color"))

    def to_frame(self) -> Frame:
        return Frame.filled(self.led_count, self.default_color).with_colors(self._map())

    @classmethod
    def from_frame(cls, frame: Frame, default_color=(0, 0, 0)) -> "BaseLayerModel":
        """Every LED that differs from `default_color` becomes an assigned LED, so `to_frame()` reproduces the frame exactly."""
        d = _rgb(default_color, "default_color")
        return cls(frame.led_count, d, {i: c for i, c in enumerate(frame.colors()) if c != d})
