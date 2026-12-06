"""Visual keyboard layout: WHERE a key is drawn. Nothing here knows about LEDs, buffer offsets or the USB protocol.

The layout and the RGB mapping (device_profile.py) are separate on purpose: the GUI can draw a keyboard from a layout alone,
and a layout position must never be used to guess an RGB buffer offset. Coordinates are in key units (1.0 = one standard key).
A layout may be partial: keys are added only when their position is actually known.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..models.layer_models import ModelError, check_id, check_name

LAYOUT_SCHEMA_VERSION = 1
UNIT = "key_unit"
_EPS = 1e-9


class DeviceProfileError(ValueError):
    """A device profile or layout is invalid. The message says why."""


def check_key_id(value, what: str = "key id") -> str:
    """Physical key identity: 1-32 printable characters (e.g. 'Esc', 'A', ';', 'Enter')."""
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 32 \
            or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise DeviceProfileError(f"{what} must be 1-32 printable characters without surrounding spaces, got {value!r}")
    return value


def _num(v, what: str, *, positive: bool) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or (v <= 0 if positive else v < 0):
        raise DeviceProfileError(f"{what} must be a finite number {'> 0' if positive else '>= 0'}, got {v!r}")
    return float(v)


def _index(v, what: str):
    if v is None:
        return None
    if type(v) is not int or v < 0:
        raise DeviceProfileError(f"{what} must be a non-negative integer or null, got {v!r}")
    return v


@dataclass(frozen=True)
class LayoutKey:
    key_id: str
    x: float                       # left edge, key units
    y: float                       # top edge, key units
    width: float = 1.0
    height: float = 1.0
    row: int | None = None         # optional logical row/column (for tools); drawing uses x/y
    column: int | None = None
    label: str | None = None       # optional legend text; defaults to key_id

    def __post_init__(self):
        s = object.__setattr__
        check_key_id(self.key_id)
        s(self, "x", _num(self.x, f"key {self.key_id!r} x", positive=False))
        s(self, "y", _num(self.y, f"key {self.key_id!r} y", positive=False))
        s(self, "width", _num(self.width, f"key {self.key_id!r} width", positive=True))
        s(self, "height", _num(self.height, f"key {self.key_id!r} height", positive=True))
        _index(self.row, f"key {self.key_id!r} row")
        _index(self.column, f"key {self.key_id!r} column")
        if self.label is not None:
            try:
                check_name(self.label, f"key {self.key_id!r} label")
            except ModelError as e:
                raise DeviceProfileError(str(e)) from None

    def overlaps(self, o: "LayoutKey") -> bool:
        return (self.x < o.x + o.width - _EPS and o.x < self.x + self.width - _EPS and
                self.y < o.y + o.height - _EPS and o.y < self.y + self.height - _EPS)


ELEMENT_KINDS = ("knob", "decorative")


@dataclass(frozen=True)
class LayoutElement:
    """A visible part of the keyboard that is NOT an RGB key (e.g. the rotary knob). It has no key identity, can never be given an
    LED or buffer offset, and is never part of any RGB mapping. Drawn by the GUI; not selectable/editable as a key."""
    element_id: str
    kind: str                      # one of ELEMENT_KINDS
    x: float
    y: float
    width: float = 1.0
    height: float = 1.0
    label: str | None = None

    def __post_init__(self):
        s = object.__setattr__
        check_key_id(self.element_id, "element id")
        if self.kind not in ELEMENT_KINDS:
            raise DeviceProfileError(f"element {self.element_id!r}: kind must be one of {ELEMENT_KINDS}, got {self.kind!r}")
        s(self, "x", _num(self.x, f"element {self.element_id!r} x", positive=False))
        s(self, "y", _num(self.y, f"element {self.element_id!r} y", positive=False))
        s(self, "width", _num(self.width, f"element {self.element_id!r} width", positive=True))
        s(self, "height", _num(self.height, f"element {self.element_id!r} height", positive=True))
        if self.label is not None:
            try:
                check_name(self.label, f"element {self.element_id!r} label")
            except ModelError as e:
                raise DeviceProfileError(str(e)) from None

    def overlaps(self, o) -> bool:
        return (self.x < o.x + o.width - _EPS and o.x < self.x + self.width - _EPS and
                self.y < o.y + o.height - _EPS and o.y < self.y + self.height - _EPS)


@dataclass(frozen=True)
class KeyboardLayout:
    layout_id: str
    name: str
    keys: tuple = ()
    note: str = ""                 # e.g. why the layout is partial; free text, never interpreted
    source: str = ""               # where the geometry comes from (e.g. 'reference-image-derived'); free text
    elements: tuple = ()           # non-key visible parts (knob); optional, so older layouts stay valid

    def __post_init__(self):
        try:
            check_id(self.layout_id, "layout_id")
            check_name(self.name, "layout name")
        except ModelError as e:
            raise DeviceProfileError(str(e)) from None
        if not isinstance(self.note, str) or not isinstance(self.source, str):
            raise DeviceProfileError("layout note and source must be text")
        keys = tuple(self.keys)
        if not all(isinstance(k, LayoutKey) for k in keys):
            raise DeviceProfileError("layout keys must be LayoutKey objects")
        seen: dict[str, str] = {}
        for k in keys:
            folded = k.key_id.casefold()
            if folded in seen:
                raise DeviceProfileError(f"duplicate physical key identity in layout: {k.key_id!r} (and {seen[folded]!r})")
            seen[folded] = k.key_id
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if a.overlaps(b):
                    raise DeviceProfileError(f"layout keys {a.key_id!r} and {b.key_id!r} overlap")
        elements = tuple(self.elements)
        if not all(isinstance(e, LayoutElement) for e in elements):
            raise DeviceProfileError("layout elements must be LayoutElement objects")
        ids = [e.element_id.casefold() for e in elements]
        if len(set(ids)) != len(ids):
            raise DeviceProfileError("duplicate element id in layout")
        clash = set(ids) & set(seen)
        if clash:
            raise DeviceProfileError(f"element id(s) {sorted(clash)} collide with key identities")
        for e in elements:
            for k in keys:
                if e.overlaps(k):
                    raise DeviceProfileError(f"layout element {e.element_id!r} overlaps key {k.key_id!r}")
        object.__setattr__(self, "keys", keys)
        object.__setattr__(self, "elements", elements)

    @property
    def bounds(self) -> tuple:
        """(min_x, min_y, max_x, max_y) over keys and elements, in key units. (0, 0, 0, 0) for an empty layout."""
        boxes = [(k.x, k.y, k.x + k.width, k.y + k.height) for k in self.keys + self.elements]
        if not boxes:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))

    def key(self, key_id: str) -> LayoutKey:
        f = key_id.casefold() if isinstance(key_id, str) else key_id
        for k in self.keys:
            if k.key_id.casefold() == f:
                return k
        raise DeviceProfileError(f"layout {self.layout_id!r} has no position for key {key_id!r}")

    def has_key(self, key_id: str) -> bool:
        return isinstance(key_id, str) and any(k.key_id.casefold() == key_id.casefold() for k in self.keys)

    @property
    def key_ids(self) -> tuple:
        return tuple(k.key_id for k in self.keys)


# ------------------------------------------------------------------ JSON (strict)
_TOP_REQ = {"schema_version", "layout_id", "name", "unit", "keys"}
_TOP_OPT = {"note", "source", "elements"}
_EL_REQ = {"element_id", "kind", "x", "y"}
_EL_OPT = {"width", "height", "label"}
_KEY_REQ = {"key_id", "x", "y"}
_KEY_OPT = {"width", "height", "row", "column", "label"}


def _keys_ok(d: Any, req: set, opt: set, where: str) -> None:
    if not isinstance(d, dict):
        raise DeviceProfileError(f"{where} must be an object")
    if req - set(d):
        raise DeviceProfileError(f"{where}: missing required field(s) {sorted(req - set(d))}")
    if set(d) - req - opt:
        raise DeviceProfileError(f"{where}: unknown field(s) {sorted(set(d) - req - opt)}")


def layout_from_dict(d: Any) -> KeyboardLayout:
    _keys_ok(d, _TOP_REQ, _TOP_OPT, "layout")
    if type(d["schema_version"]) is not int or d["schema_version"] != LAYOUT_SCHEMA_VERSION:
        raise DeviceProfileError(f"unsupported layout schema version {d['schema_version']!r}")
    if d["unit"] != UNIT:
        raise DeviceProfileError(f"layout unit must be {UNIT!r}, got {d['unit']!r}")
    if not isinstance(d["keys"], list):
        raise DeviceProfileError("layout keys must be a list")
    keys = []
    for i, k in enumerate(d["keys"]):
        _keys_ok(k, _KEY_REQ, _KEY_OPT, f"layout keys[{i}]")
        keys.append(LayoutKey(k["key_id"], k["x"], k["y"], k.get("width", 1.0), k.get("height", 1.0),
                              k.get("row"), k.get("column"), k.get("label")))
    els = d.get("elements", [])
    if not isinstance(els, list):
        raise DeviceProfileError("layout elements must be a list")
    elements = []
    for i, e in enumerate(els):
        _keys_ok(e, _EL_REQ, _EL_OPT, f"layout elements[{i}]")
        elements.append(LayoutElement(e["element_id"], e["kind"], e["x"], e["y"], e.get("width", 1.0), e.get("height", 1.0), e.get("label")))
    return KeyboardLayout(d["layout_id"], d["name"], tuple(keys), d.get("note", ""), d.get("source", ""), tuple(elements))


def layout_to_dict(layout: KeyboardLayout) -> dict:
    return {"schema_version": LAYOUT_SCHEMA_VERSION, "layout_id": layout.layout_id, "name": layout.name, "unit": UNIT,
            "note": layout.note, "source": layout.source,
            "elements": [{"element_id": e.element_id, "kind": e.kind, "x": e.x, "y": e.y, "width": e.width, "height": e.height,
                          "label": e.label} for e in layout.elements],
            "keys": [{"key_id": k.key_id, "x": k.x, "y": k.y, "width": k.width, "height": k.height, "row": k.row,
                      "column": k.column, "label": k.label} for k in layout.keys]}


def load_layout(path) -> KeyboardLayout:
    try:
        return layout_from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as e:
        raise DeviceProfileError(f"cannot read layout {path}: {e}") from None
