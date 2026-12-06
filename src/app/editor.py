"""EditorSession: the application state behind the GUI (no Qt, no hardware).

Holds the current scene, the key selection, the selected layer and the undo/redo history, and talks to scene storage. The GUI only
displays this state and calls its methods; the colour/layer logic stays in the engine, the scene models and src/app/scene_ops.py.

Every user edit is ONE `commit(new_scene, label)`: a multi-key colour change is one undo step, and an undo restores the previous
immutable scene object, so effect-layer configuration is never lost. The session never opens a device or sends anything.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from ..devices import DeviceProfile, DeviceProfileError, check_scene_for_profile
from ..engine import BlendMode
from ..models import LayerModel, SceneError, SceneModel, new_scene, new_scene_id
from ..models.layer_models import ModelError
from ..storage import SceneStorage, SceneStorageError
from .color_input import format_hex
from .scene_ops import SceneOpError, set_key_colors, split_mapped

BASE_LAYER = "__base__"            # pseudo layer id for the always-present base layer in selection state
MAX_HISTORY = 200


class EditorError(Exception):
    """An editor action was refused or failed; the message is meant for the user."""


@dataclass(frozen=True)
class ApplyResult:
    applied: tuple                 # key ids that were changed (mapped keys)
    skipped_unmapped: tuple        # selected keys without RGB mapping (ignored)


def _content(scene: SceneModel) -> SceneModel:
    return replace(scene, created=None, modified=None)         # storage-managed timestamps do not make a scene "dirty"


class EditorSession:
    def __init__(self, profile: DeviceProfile, storage: SceneStorage, scene: SceneModel | None = None):
        if profile.layout is None:
            raise EditorError("the device profile has no keyboard layout")
        self.profile = profile
        self.storage = storage
        self._listeners: list[Callable[[], None]] = []
        self._undo: list[tuple] = []
        self._redo: list[tuple] = []
        self.selection: tuple = ()
        self.selected_layer: str = BASE_LAYER
        self.scene = scene or self._fresh_scene("Untitled scene")
        self._saved = _content(self.scene) if scene else None
        self._persisted = False

    # --- change notification ---------------------------------------------------------------------------------
    def subscribe(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def _changed(self) -> None:
        for fn in list(self._listeners):
            fn()

    # --- scene lifecycle --------------------------------------------------------------------------------------
    def _fresh_scene(self, name: str) -> SceneModel:
        return new_scene(name, self.profile.led_count, device_layout=self.profile.profile_id)

    def _reset(self, scene: SceneModel, saved: bool) -> None:
        self.scene = scene
        self._undo.clear()
        self._redo.clear()
        self._saved = _content(scene) if saved else None
        self._persisted = saved
        self.selected_layer = BASE_LAYER
        self._changed()

    def new_scene(self, name: str = "Untitled scene") -> None:
        try:
            self._reset(self._fresh_scene(name), saved=False)
        except SceneError as e:
            raise EditorError(str(e)) from None

    def load_scene(self, scene_id: str) -> None:
        try:
            scene = self.storage.load(scene_id)
            check_scene_for_profile(scene, self.profile)
        except (SceneStorageError, DeviceProfileError) as e:
            raise EditorError(f"cannot open scene: {e}") from None
        self._reset(scene, saved=True)

    def save(self) -> SceneModel:
        try:
            saved = self.storage.save(self.scene, overwrite=self.storage.exists(self.scene.scene_id))
        except SceneStorageError as e:
            raise EditorError(f"cannot save: {e}") from None
        self.scene = saved                                       # carries the storage-stamped timestamps; no undo entry
        self._saved = _content(saved)
        self._persisted = True
        self._changed()
        return saved

    def delete_scene(self, scene_id: str) -> None:
        try:
            self.storage.delete(scene_id)
        except SceneStorageError as e:
            raise EditorError(f"cannot delete: {e}") from None
        if scene_id == self.scene.scene_id:                      # the open scene stays on screen as an unsaved scene
            self._saved, self._persisted = None, False
        self._changed()

    def list_saved(self) -> list:
        return self.storage.list_scenes()

    @property
    def is_dirty(self) -> bool:
        return self._saved is None or _content(self.scene) != self._saved

    @property
    def is_persisted(self) -> bool:
        return self._persisted

    # --- undo / redo ------------------------------------------------------------------------------------------
    def commit(self, scene: SceneModel, label: str) -> bool:
        """Make `scene` current as ONE undo step. Returns False (and records nothing) if nothing actually changed."""
        if _content(scene) == _content(self.scene):
            return False
        self._undo.append((label, self.scene))
        del self._undo[:-MAX_HISTORY]
        self._redo.clear()
        self.scene = scene
        self._fix_layer_selection()
        self._changed()
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str | None:
        return self._undo[-1][0] if self._undo else None

    @property
    def redo_label(self) -> str | None:
        return self._redo[-1][0] if self._redo else None

    def _keep_stamps(self, target: SceneModel) -> SceneModel:
        return replace(target, created=self.scene.created, modified=self.scene.modified)

    def undo(self) -> bool:
        if not self._undo:
            return False
        label, previous = self._undo.pop()
        self._redo.append((label, self.scene))
        self.scene = self._keep_stamps(previous)
        self._fix_layer_selection()
        self._changed()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        label, nxt = self._redo.pop()
        self._undo.append((label, self.scene))
        self.scene = self._keep_stamps(nxt)
        self._fix_layer_selection()
        self._changed()
        return True

    # --- key selection (not part of the undo history) -----------------------------------------------------------
    def _canon(self, key_id: str) -> str:
        try:
            return self.profile.layout.key(key_id).key_id
        except DeviceProfileError as e:                        # a key that is not in the layout (including the knob)
            raise EditorError(str(e)) from None

    def _ordered(self, keys) -> tuple:
        wanted = {self._canon(k).casefold() for k in keys}
        return tuple(k.key_id for k in self.profile.layout.keys if k.key_id.casefold() in wanted)

    def set_selection(self, keys) -> None:
        self.selection = self._ordered(keys)
        self._changed()

    def select_key(self, key_id: str, additive: bool = False) -> None:
        """Plain click: select only this key. additive (Ctrl-click): toggle it in the current selection."""
        cur = list(self.selection)
        k = self._canon(key_id)
        if additive:
            cur = [c for c in cur if c != k] if k in cur else cur + [k]
        else:
            cur = [k]
        self.set_selection(cur)

    def clear_selection(self) -> None:
        self.set_selection(())

    def select_all_mapped(self) -> None:
        self.set_selection([m.key_id for m in self.profile.mappings if self.profile.layout.has_key(m.key_id)])

    @property
    def selected_mapped(self) -> tuple:
        return tuple(split_mapped(self.profile, self.selection)[0])

    @property
    def selected_unmapped(self) -> tuple:
        return tuple(split_mapped(self.profile, self.selection)[1])

    # --- colour editing -----------------------------------------------------------------------------------------
    def apply_color(self, rgb) -> ApplyResult:
        """Set the base colour of every selected MAPPED key as one undoable edit. Unmapped selected keys are ignored and reported."""
        mapped, unmapped = self.selected_mapped, self.selected_unmapped
        if not mapped:
            raise EditorError("no editable key selected (keys without an RGB mapping cannot be coloured)")
        try:
            scene = set_key_colors(self.scene, self.profile, mapped, rgb)
        except (SceneOpError, DeviceProfileError, SceneError) as e:
            raise EditorError(str(e)) from None
        n = len(mapped)
        self.commit(scene, f"Colour {format_hex(rgb)} on {mapped[0] if n == 1 else f'{n} keys'}")
        return ApplyResult(mapped, tuple(unmapped))

    # --- scene / layer edits (each one undo step) ---------------------------------------------------------------
    def rename(self, name: str) -> None:
        try:
            self.commit(self.scene.rename(name), "Rename scene")
        except (SceneError, ModelError) as e:
            raise EditorError(str(e)) from None

    def _edit(self, label: str, fn) -> None:
        try:
            self.commit(fn(self.scene), label)
        except (SceneError, ModelError) as e:
            raise EditorError(str(e)) from None

    def _next_layer_id(self) -> str:
        used = {l.layer_id for l in self.scene.layers}
        n = 1
        while f"layer-{n}" in used:
            n += 1
        return f"layer-{n}"

    def add_static_layer(self, rgb, use_selection: bool = True) -> str:
        """Add a static-colour effect layer on top (the only effect type that exists). Masked to the selected mapped keys if any."""
        mask = None
        leds = sorted(self.profile.led_for_key(k) for k in self.selected_mapped) if use_selection else []
        if leds:
            mask = tuple(leds)
        layer_id = self._next_layer_id()
        layer = LayerModel(layer_id, "Static colour", "static", config={"color": format_hex(rgb)}, mask=mask)
        self._edit("Add layer", lambda s: s.add_layer(layer))
        self.selected_layer = layer_id
        self._changed()
        return layer_id

    def remove_layer(self, layer_id: str) -> None:
        self._edit("Remove layer", lambda s: s.remove_layer(layer_id))

    def set_layer_enabled(self, layer_id: str, enabled: bool) -> None:
        self._edit("Enable layer" if enabled else "Disable layer", lambda s: s.set_enabled(layer_id, enabled))

    def move_layer(self, layer_id: str, delta: int) -> None:
        """delta=+1 moves the layer UP the stack (towards the top / later in the compositing order), -1 down."""
        ids = [l.layer_id for l in self.scene.layers]
        if layer_id not in ids:
            raise EditorError(f"no layer {layer_id!r}")
        new = ids.index(layer_id) + delta
        if not 0 <= new < len(ids):
            return
        self._edit("Reorder layers", lambda s: s.move_layer(layer_id, new))

    def set_layer_blend_mode(self, layer_id: str, mode) -> None:
        mode = BlendMode(mode) if not isinstance(mode, BlendMode) else mode
        self._edit("Change blend mode", lambda s: s.update_layer(layer_id, blend_mode=mode))

    def set_layer_opacity(self, layer_id: str, opacity: float) -> None:
        self._edit("Change opacity", lambda s: s.update_layer(layer_id, opacity=opacity))

    def select_layer(self, layer_id: str) -> None:
        if layer_id != BASE_LAYER and layer_id not in [l.layer_id for l in self.scene.layers]:
            raise EditorError(f"no layer {layer_id!r}")
        self.selected_layer = layer_id
        self._changed()

    def _fix_layer_selection(self) -> None:
        if self.selected_layer != BASE_LAYER and self.selected_layer not in [l.layer_id for l in self.scene.layers]:
            self.selected_layer = BASE_LAYER
