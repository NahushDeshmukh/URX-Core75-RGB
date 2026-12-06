"""Layers and the layer stack. Everything is immutable: every change returns a NEW object, so changing the base layer can never
alter an effect layer (and vice versa), and switching an effect off and on again loses nothing.

ONE rendering flag (user decision 2026-12-05): `EffectLayer.enabled`. A disabled layer keeps every setting but contributes
nothing; the future GUI's eye icon simply toggles this flag. The base layer ALWAYS exists and has no flag: it cannot be switched off.
If a separate editor-only visibility is ever needed, add a second field then (extension point); it is deliberately not here now.

Order: `LayerStack.layers[0]` is the lowest effect layer (just above the base), the last one is the top. Composition is
bottom to top, so the result is deterministic.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Iterable

from .blend import BlendMode, quantise_opacity
from .effects import Effect
from .frame import EngineError, Frame, Rgb


class Direction(str, Enum):
    FORWARD = "forward"
    REVERSE = "reverse"


MAX_SPEED = 100.0


@dataclass(frozen=True)
class BaseLayer:
    """The user's individually assigned per-key colours. Never modified by effects."""
    frame: Frame

    def with_color(self, led: int, rgb: Rgb) -> "BaseLayer":
        return replace(self, frame=self.frame.with_color(led, rgb))

    def with_frame(self, frame: Frame) -> "BaseLayer":
        if frame.led_count != self.frame.led_count:
            raise EngineError("new base frame has a different LED count")
        return replace(self, frame=frame)


@dataclass(frozen=True)
class EffectLayer:
    layer_id: str
    name: str
    effect: Effect
    enabled: bool = True
    opacity: float = 1.0
    blend_mode: BlendMode = BlendMode.ALPHA
    mask: frozenset | None = None          # LED indices this layer may touch; None = every LED
    speed: float = 1.0                     # multiples of the base period (effects that animate); 0 = frozen. Persistent setting
    direction: Direction = Direction.FORWARD   # sign of the phase advance. Persistent setting (the phase itself is runtime state)

    def __post_init__(self):
        if not isinstance(self.layer_id, str) or not self.layer_id:
            raise EngineError("layer_id must be a non-empty string")
        if not isinstance(self.effect, Effect):
            raise EngineError("effect must be an Effect")
        quantise_opacity(self.opacity)                         # validates
        if type(self.speed) not in (int, float) or not math.isfinite(self.speed) or not 0 <= self.speed <= MAX_SPEED:
            raise EngineError(f"speed must be a number in 0..{MAX_SPEED:g}, got {self.speed!r}")
        try:
            object.__setattr__(self, "direction", Direction(self.direction))
        except ValueError:
            raise EngineError(f"direction must be 'forward' or 'reverse', got {self.direction!r}") from None
        object.__setattr__(self, "blend_mode", BlendMode(self.blend_mode))
        if self.mask is not None:
            m = frozenset(self.mask)
            if any(type(i) is not int or i < 0 for i in m):
                raise EngineError("mask must contain non-negative LED indices")
            object.__setattr__(self, "mask", m)

    @property
    def opacity_q(self) -> int:
        return quantise_opacity(self.opacity)

    @property
    def signed_speed(self) -> float:
        """Phase advance per base period: +speed forward, -speed reverse."""
        return self.speed if self.direction is Direction.FORWARD else -self.speed

    def changed(self, **changes) -> "EffectLayer":
        """Copy with some settings changed (validated again). The layer_id cannot change."""
        if "layer_id" in changes:
            raise EngineError("layer_id is immutable")
        return replace(self, **changes)


@dataclass(frozen=True)
class LayerStack:
    base: BaseLayer
    layers: tuple = field(default_factory=tuple)

    def __post_init__(self):
        object.__setattr__(self, "layers", tuple(self.layers))
        ids = [l.layer_id for l in self.layers]
        if len(set(ids)) != len(ids):
            raise EngineError("layer ids must be unique")
        if not all(isinstance(l, EffectLayer) for l in self.layers):
            raise EngineError("layers must be EffectLayer objects")

    @property
    def led_count(self) -> int:
        return self.base.frame.led_count

    def get(self, layer_id: str) -> EffectLayer:
        for l in self.layers:
            if l.layer_id == layer_id:
                return l
        raise EngineError(f"no layer {layer_id!r}")

    def _index(self, layer_id: str) -> int:
        self.get(layer_id)
        return [l.layer_id for l in self.layers].index(layer_id)

    # --- base edits: effect layers are carried over untouched --------------------------------------------------
    def with_base_color(self, led: int, rgb: Rgb) -> "LayerStack":
        return LayerStack(self.base.with_color(led, rgb), self.layers)

    def with_base(self, base: BaseLayer) -> "LayerStack":
        if base.frame.led_count != self.led_count:
            raise EngineError("new base has a different LED count")
        return LayerStack(base, self.layers)

    # --- layer edits ------------------------------------------------------------------------------------------
    def add_layer(self, layer: EffectLayer, index: int | None = None) -> "LayerStack":
        ls = list(self.layers)
        ls.insert(len(ls) if index is None else index, layer)
        return LayerStack(self.base, tuple(ls))

    def remove_layer(self, layer_id: str) -> "LayerStack":
        i = self._index(layer_id)
        return LayerStack(self.base, self.layers[:i] + self.layers[i + 1:])

    def move_layer(self, layer_id: str, new_index: int) -> "LayerStack":
        if not 0 <= new_index < len(self.layers):
            raise EngineError("new_index out of range")
        ls = list(self.layers)
        ls.insert(new_index, ls.pop(self._index(layer_id)))
        return LayerStack(self.base, tuple(ls))

    def update_layer(self, layer_id: str, **changes) -> "LayerStack":
        i = self._index(layer_id)
        ls = list(self.layers)
        ls[i] = ls[i].changed(**changes)
        return LayerStack(self.base, tuple(ls))

    def set_enabled(self, layer_id: str, enabled: bool) -> "LayerStack":
        return self.update_layer(layer_id, enabled=bool(enabled))
