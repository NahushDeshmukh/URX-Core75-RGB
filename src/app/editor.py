"""EditorSession: the application state behind the GUI (no Qt, no hardware).

Holds the current scene, the key selection, the selected layer and the undo/redo history, and talks to scene storage. The GUI only
displays this state and calls its methods; the colour/layer logic stays in the engine, the scene models and src/app/scene_ops.py.

Every user edit is ONE `commit(new_scene, label)`: a multi-key colour change is one undo step, and an undo restores the previous
immutable scene object, so effect-layer configuration is never lost. The session never opens a device or sends anything.

TRANSIENT EDITS (slider drags): `preview_layer_change` / `preview_layer_param` build a candidate scene from the committed scene and show it
through `display_scene` WITHOUT touching the undo history or `scene`. A drag ends with a normal edit (one undo entry whose "before" is the
untouched committed scene) or with `cancel_preview()` (nothing was ever applied). An invalid candidate raises EditorError and leaves both
the committed scene and the previous valid candidate as they were. Any real commit, undo, redo or scene replacement drops the candidate.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable, Mapping

from ..devices import DeviceProfile, DeviceProfileError, check_scene_for_profile
from ..engine import BlendMode
from ..models import LayerModel, SceneError, SceneModel, new_effect_layer, new_scene, new_scene_id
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
        self._replaced_listeners: list[Callable[[], None]] = []
        self._transient_listeners: list[Callable[[], None]] = []
        self._transient: SceneModel | None = None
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

    def subscribe_scene_replaced(self, fn: Callable[[], None]) -> None:
        """Called when the whole scene is replaced (new scene, load), NOT on ordinary edits, undo or redo. The preview uses it to restart
        its runtime animation state: a new or loaded scene starts at phase 0."""
        self._replaced_listeners.append(fn)

    def subscribe_transient(self, fn: Callable[[], None]) -> None:
        """Called when a transient (drag) candidate is set or cancelled: a light notification, NOT a full change (no panel rebuild)."""
        self._transient_listeners.append(fn)

    def _notify_transient(self) -> None:
        for fn in list(self._transient_listeners):
            fn()

    @property
    def display_scene(self) -> SceneModel:
        """What the preview should show: the transient candidate during a drag, otherwise the committed scene."""
        return self._transient if self._transient is not None else self.scene

    @property
    def has_preview_edit(self) -> bool:
        return self._transient is not None

    def _changed(self) -> None:
        for fn in list(self._listeners):
            fn()

    # --- scene lifecycle --------------------------------------------------------------------------------------
    def _fresh_scene(self, name: str) -> SceneModel:
        return new_scene(name, self.profile.led_count, device_layout=self.profile.profile_id)

    def _reset(self, scene: SceneModel, saved: bool) -> None:
        self.scene = scene
        self._transient = None
        self._undo.clear()
        self._redo.clear()
        self._saved = _content(scene) if saved else None
        self._persisted = saved
        self.selected_layer = BASE_LAYER
        for fn in list(self._replaced_listeners):
            fn()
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
        had_candidate, self._transient = self._transient is not None, None          # any real edit ends a drag candidate
        if _content(scene) == _content(self.scene):
            if had_candidate:
                self._notify_transient()                                              # the picture returns to the committed scene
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
        self._transient = None
        self._redo.append((label, self.scene))
        self.scene = self._keep_stamps(previous)
        self._fix_layer_selection()
        self._changed()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        label, nxt = self._redo.pop()
        self._transient = None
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
        except (SceneError, ModelError, TypeError) as e:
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

    # --- effect layers (Step 2b). Every method below is exactly ONE undo step (or none if nothing actually changes). The effect type's
    #     registry metadata is the source of truth: nothing here knows any effect's settings. Layer ids never change, so none of these edits
    #     can restart a running animation (the preview keeps phase per layer id). Base colours are never touched.
    def add_effect_layer(self, effect_type: str, *, use_selection: bool = True, name: str | None = None, **settings) -> str:
        """Add a layer of a registered effect type on top, with that type's default palette and settings (`settings` may override any
        LayerModel field, e.g. palette=, config=, speed=, direction=, blend_mode=, opacity=). Masked to the selected mapped keys if any."""
        leds = sorted(self.profile.led_for_key(k) for k in self.selected_mapped) if use_selection else []
        if leds and "mask" not in settings:
            settings["mask"] = tuple(leds)
        layer_id = self._next_layer_id()
        try:
            layer = new_effect_layer(effect_type, layer_id, name, **settings)
        except (SceneError, ModelError, TypeError) as e:
            raise EditorError(str(e)) from None
        self._edit("Add effect layer", lambda s: s.add_layer(layer))
        self.selected_layer = layer_id
        self._changed()
        return layer_id

    def _update_layer(self, layer_id: str, label: str, **changes) -> None:
        self._edit(label, lambda s: s.update_layer(layer_id, **changes))

    def _layer(self, layer_id: str) -> LayerModel:
        try:
            return self.scene.get_layer(layer_id)
        except SceneError as e:
            raise EditorError(str(e)) from None

    def rename_layer(self, layer_id: str, name: str) -> None:
        self._update_layer(layer_id, "Rename layer", name=name)

    def set_layer_effect_type(self, layer_id: str, effect_type: str) -> None:
        """Switch the layer to another registered effect type; shared valid settings, blend, opacity, speed, direction and mask are kept."""
        layer = self._layer(layer_id)
        try:
            new = layer.with_effect_type(effect_type)
        except (SceneError, ModelError) as e:
            raise EditorError(str(e)) from None
        self._edit("Change effect type", lambda s: s.update_layer(layer_id, effect_type=new.effect_type, config=new.config,
                                                                  palette=new.palette, name=new.name))

    def set_layer_palette(self, layer_id: str, colours) -> None:
        try:
            palette = tuple(colours)
        except TypeError:
            raise EditorError("a palette must be a list of colours") from None
        self._update_layer(layer_id, "Change palette", palette=palette)

    def set_layer_speed(self, layer_id: str, speed: float) -> None:
        self._update_layer(layer_id, "Change speed", speed=speed)

    def set_layer_direction(self, layer_id: str, direction: str) -> None:
        self._update_layer(layer_id, "Change direction", direction=direction)

    def set_layer_param(self, layer_id: str, key: str, value) -> None:
        """Change ONE effect setting (validated by the effect type's metadata: type, range, colour format; unknown keys are refused)."""
        self.set_layer_config(layer_id, {key: value}, label=f"Change {key}")

    def set_layer_config(self, layer_id: str, settings: Mapping, label: str = "Change effect settings") -> None:
        """Change several effect settings as ONE undo step; settings not mentioned keep their current value."""
        cfg = {**self._layer(layer_id).config, **dict(settings)}
        self._update_layer(layer_id, label, config=cfg)

    def set_layer_mask(self, layer_id: str, key_ids) -> None:
        """Restrict the layer to these keys. Every key needs a verified RGB mapping (an LED index only ever comes from the mapping)."""
        keys = list(key_ids)
        if not keys:
            raise EditorError("an empty mask would hide the layer; use clear_layer_mask to affect every key")
        mapped, unmapped = split_mapped(self.profile, keys)
        if unmapped:
            raise EditorError(f"no RGB mapping for key(s) {unmapped}: they cannot be part of a mask")
        self._update_layer(layer_id, "Change mask", mask=tuple(sorted({self.profile.led_for_key(k) for k in mapped})))

    def set_layer_mask_from_selection(self, layer_id: str) -> None:
        if not self.selected_mapped:
            raise EditorError("select at least one key with an RGB mapping first")
        self.set_layer_mask(layer_id, self.selected_mapped)

    def clear_layer_mask(self, layer_id: str) -> None:
        self._update_layer(layer_id, "Clear mask", mask=None)

    def layer_mask_keys(self, layer_id: str):
        """Key ids of the layer mask (None = every key). LEDs of a loaded scene that have no mapped key are not listed here."""
        mask = self._layer(layer_id).mask
        if mask is None:
            return None
        return tuple(k for k in (self.profile.key_for_led(i) for i in mask if i < self.profile.led_count) if k is not None)

    def duplicate_layer(self, layer_id: str) -> str:
        """Copy of a layer (every setting) placed directly above it, with a fresh id; the copy starts its own animation at phase 0."""
        src = self._layer(layer_id)
        new_id = self._next_layer_id()
        ids = [l.layer_id for l in self.scene.layers]
        try:
            copy = replace(src, layer_id=new_id, name=(src.name + " copy")[:100])
        except (SceneError, ModelError) as e:
            raise EditorError(str(e)) from None
        self._edit("Duplicate layer", lambda s: s.add_layer(copy, ids.index(layer_id) + 1))
        self.selected_layer = new_id
        self._changed()
        return new_id

    # --- transient (drag) edits ---------------------------------------------------------------------------------
    def preview_layer_change(self, layer_id: str, **changes) -> None:
        """Show `changes` to a layer without committing (see the module docstring). Invalid values raise EditorError and change nothing."""
        try:
            candidate = self.scene.update_layer(layer_id, **changes)
        except (SceneError, ModelError, TypeError) as e:
            raise EditorError(str(e)) from None
        self._transient = candidate if _content(candidate) != _content(self.scene) else None
        self._notify_transient()

    def preview_layer_param(self, layer_id: str, key: str, value) -> None:
        self.preview_layer_change(layer_id, config={**self._layer(layer_id).config, key: value})

    def commit_preview(self, label: str) -> bool:
        """Commit the current candidate as ONE undo entry. False if there is none or it equals the committed scene."""
        candidate, self._transient = self._transient, None
        if candidate is None:
            return False
        if self.commit(candidate, label):
            return True
        self._notify_transient()
        return False

    def cancel_preview(self) -> None:
        """Drop the candidate: the committed scene was never changed, so nothing needs undoing."""
        if self._transient is not None:
            self._transient = None
            self._notify_transient()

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
