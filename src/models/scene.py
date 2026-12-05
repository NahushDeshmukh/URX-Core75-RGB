"""SceneModel: one complete lighting scene (base colours + ordered effect layers + metadata) and its strict JSON form.

Hardware-free and GUI-free. A scene never stores USB packets, device paths or transport settings (ARCHITECTURE section 4/10).
`to_stack()` / `render()` connect a scene to the engine compositor with the layer order exactly as stored.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field, replace
from typing import Any

from ..engine import Frame, LayerStack, BaseLayer, compose
from .layer_models import (BaseLayerModel, DIRECTIONS, LayerModel, ModelError, check_id, check_name, hex_to_rgb, rgb_to_hex)

SCHEMA_VERSION = 1
_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
MAX_DESCRIPTION = 2000


class SceneError(ModelError):
    """A scene (object or JSON) is invalid or unsupported."""


def new_scene_id() -> str:
    return "scene-" + uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class SceneModel:
    scene_id: str
    name: str
    base: BaseLayerModel                      # always present
    layers: tuple = ()                        # bottom -> top, exactly the compositor's order
    description: str = ""
    created: str | None = None                # 'YYYY-MM-DDTHH:MM:SSZ' (UTC) or None
    modified: str | None = None
    device_layout: str | None = None          # optional layout identifier (e.g. 'urx_core75_se'); never transport details
    metadata: dict = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self):
        s = object.__setattr__
        try:
            check_id(self.scene_id, "scene_id")
            check_name(self.name, "scene name")
            if not isinstance(self.description, str) or len(self.description) > MAX_DESCRIPTION:
                raise ModelError(f"description must be text of at most {MAX_DESCRIPTION} characters")
            if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
                raise ModelError(f"unsupported schema version {self.schema_version!r} (this build uses {SCHEMA_VERSION})")
            if not isinstance(self.base, BaseLayerModel):
                raise ModelError("a scene must have a base layer")
            layers = tuple(self.layers)
            if not all(isinstance(l, LayerModel) for l in layers):
                raise ModelError("layers must be LayerModel objects")
            ids = [l.layer_id for l in layers]
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                raise ModelError(f"duplicate layer ids: {dup}")
            for l in layers:
                if l.mask is not None and any(i >= self.base.led_count for i in l.mask):
                    raise ModelError(f"layer {l.layer_id!r}: mask has an LED index >= led_count {self.base.led_count}")
            s(self, "layers", layers)
            for f_ in ("created", "modified"):
                v = getattr(self, f_)
                if v is not None and not (isinstance(v, str) and _TIME_RE.fullmatch(v)):
                    raise ModelError(f"{f_} must be 'YYYY-MM-DDTHH:MM:SSZ' or null, got {v!r}")
            if self.device_layout is not None:
                check_id(self.device_layout, "device_layout")
            if not isinstance(self.metadata, dict):
                raise ModelError("metadata must be an object")
            s(self, "metadata", json.loads(json.dumps(self.metadata, allow_nan=False)))
        except SceneError:
            raise
        except (ModelError, TypeError, ValueError) as e:
            raise SceneError(str(e)) from None

    # --- reading ----------------------------------------------------------------------------------------------
    @property
    def led_count(self) -> int:
        return self.base.led_count

    def get_layer(self, layer_id: str) -> LayerModel:
        for l in self.layers:
            if l.layer_id == layer_id:
                return l
        raise SceneError(f"no layer {layer_id!r}")

    def _index(self, layer_id: str) -> int:
        self.get_layer(layer_id)
        return [l.layer_id for l in self.layers].index(layer_id)

    # --- edits: always a NEW scene; unrelated parts are carried over untouched --------------------------------------
    def rename(self, name: str) -> "SceneModel":
        return replace(self, name=name)

    def with_base_color(self, led: int, rgb) -> "SceneModel":
        return replace(self, base=self.base.with_color(led, rgb))           # layers are the same objects

    def with_base(self, base: BaseLayerModel) -> "SceneModel":
        if base.led_count != self.led_count:
            raise SceneError("the new base layer has a different LED count")
        return replace(self, base=base)

    def add_layer(self, layer: LayerModel, index: int | None = None) -> "SceneModel":
        ls = list(self.layers)
        ls.insert(len(ls) if index is None else index, layer)
        return replace(self, layers=tuple(ls))

    def remove_layer(self, layer_id: str) -> "SceneModel":
        i = self._index(layer_id)
        return replace(self, layers=self.layers[:i] + self.layers[i + 1:])

    def move_layer(self, layer_id: str, new_index: int) -> "SceneModel":
        if not 0 <= new_index < len(self.layers):
            raise SceneError("new_index out of range")
        ls = list(self.layers)
        ls.insert(new_index, ls.pop(self._index(layer_id)))
        return replace(self, layers=tuple(ls))

    def update_layer(self, layer_id: str, /, **changes) -> "SceneModel":
        i = self._index(layer_id)
        ls = list(self.layers)
        ls[i] = ls[i].changed(**changes)
        return replace(self, layers=tuple(ls))

    def set_enabled(self, layer_id: str, enabled: bool) -> "SceneModel":
        return self.update_layer(layer_id, enabled=enabled)

    # --- connection to the engine -------------------------------------------------------------------------------
    def to_stack(self) -> LayerStack:
        """Engine stack: base frame + effect layers in the stored order. Nothing here touches hardware."""
        return LayerStack(BaseLayer(self.base.to_frame()), tuple(l.to_engine(self.led_count) for l in self.layers))

    def render(self, t: float = 0.0) -> Frame:
        return compose(self.to_stack(), t)


def new_scene(name: str, led_count: int, scene_id: str | None = None, **kw) -> SceneModel:
    return SceneModel(scene_id or new_scene_id(), name, BaseLayerModel(led_count), **kw)


# ------------------------------------------------------------------ JSON form (strict)
_TOP_REQUIRED = {"schema_version", "scene_id", "name", "base_layer", "layers"}
_TOP_OPTIONAL = {"description", "created", "modified", "device_layout", "metadata"}
_BASE_REQUIRED = {"led_count", "default_color"}
_BASE_OPTIONAL = {"colors"}
_LAYER_REQUIRED = {"layer_id", "name", "effect_type"}
_LAYER_OPTIONAL = {"enabled", "blend_mode", "opacity", "palette", "speed", "direction", "mask", "config"}


def _keys(d: Any, required: set, optional: set, where: str) -> None:
    if not isinstance(d, dict):
        raise SceneError(f"{where} must be an object")
    missing = sorted(required - set(d))
    if missing:
        raise SceneError(f"{where}: missing required field(s) {missing}")
    unknown = sorted(set(d) - required - optional)
    if unknown:
        raise SceneError(f"{where}: unknown field(s) {unknown}")


def scene_to_dict(scene: SceneModel) -> dict:
    return {
        "schema_version": scene.schema_version, "scene_id": scene.scene_id, "name": scene.name, "description": scene.description,
        "created": scene.created, "modified": scene.modified, "device_layout": scene.device_layout, "metadata": scene.metadata,
        "base_layer": {"led_count": scene.base.led_count, "default_color": rgb_to_hex(scene.base.default_color),
                       "colors": {str(led): rgb_to_hex(c) for led, c in scene.base.colors}},
        "layers": [{"layer_id": l.layer_id, "name": l.name, "effect_type": l.effect_type, "enabled": l.enabled,
                    "blend_mode": l.blend_mode.value, "opacity": l.opacity, "palette": [rgb_to_hex(c) for c in l.palette],
                    "speed": l.speed, "direction": l.direction, "mask": None if l.mask is None else list(l.mask),
                    "config": l.config} for l in scene.layers]}


def scene_from_dict(d: Any) -> SceneModel:
    """Parse and validate current-schema scene data (older versions go through storage.migrations first)."""
    _keys(d, _TOP_REQUIRED, _TOP_OPTIONAL, "scene")
    if type(d["schema_version"]) is not int or d["schema_version"] != SCHEMA_VERSION:
        raise SceneError(f"unsupported schema version {d['schema_version']!r} (this build reads version {SCHEMA_VERSION})")
    b = d["base_layer"]
    _keys(b, _BASE_REQUIRED, _BASE_OPTIONAL, "base_layer")
    colors = b.get("colors", {})
    if not isinstance(colors, dict):
        raise SceneError("base_layer.colors must be an object mapping LED index to '#RRGGBB'")
    parsed_colors = {}
    for k, v in colors.items():
        if not (isinstance(k, str) and k.isascii() and k.isdigit()):
            raise SceneError(f"base_layer.colors: key {k!r} is not an LED index")
        parsed_colors[int(k)] = v
    if not isinstance(d["layers"], list):
        raise SceneError("layers must be a list")
    try:
        base = BaseLayerModel(b["led_count"], b["default_color"], parsed_colors)
    except ModelError as e:
        raise SceneError(f"base_layer: {e}") from None
    layers = []
    for i, l in enumerate(d["layers"]):
        _keys(l, _LAYER_REQUIRED, _LAYER_OPTIONAL, f"layers[{i}]")
        try:
            layers.append(LayerModel(l["layer_id"], l["name"], l["effect_type"], l.get("enabled", True), l.get("blend_mode", "alpha"),
                                     l.get("opacity", 1.0), tuple(l.get("palette", ())), l.get("speed", 1.0),
                                     l.get("direction", "forward"), l.get("mask"), l.get("config", {})))
        except (ModelError, TypeError) as e:
            raise SceneError(f"layers[{i}] ({l.get('layer_id')!r}): {e}") from None
    return SceneModel(d["scene_id"], d["name"], base, tuple(layers), d.get("description", ""), d.get("created"), d.get("modified"),
                      d.get("device_layout"), d.get("metadata", {}), d["schema_version"])


def validate_scene(scene: SceneModel) -> None:
    """Full re-validation of an existing object (catches objects forged around the constructors) via a JSON round trip."""
    if not isinstance(scene, SceneModel):
        raise SceneError("not a SceneModel")
    try:
        again = scene_from_dict(json.loads(json.dumps(scene_to_dict(scene), allow_nan=False)))
    except (TypeError, ValueError, AttributeError, KeyError) as e:
        raise SceneError(f"scene cannot be serialised: {e}") from None
    if again != scene:
        raise SceneError("scene does not survive a JSON round trip unchanged")
