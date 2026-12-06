"""Scene edits that need the device profile (key identities). Pure functions over immutable scenes: each returns ONE new scene,
so a multi-key edit is a single step in the undo history. Nothing here touches hardware.

Editing is by RGB mapping only: a key without an RGB mapping is never editable, and a visual position is never used to find an LED.
"""
from __future__ import annotations

from ..devices import DeviceProfile, check_scene_for_profile
from ..engine import check_rgb
from ..models import SceneModel
from ..models.layer_models import ModelError


class SceneOpError(ValueError):
    """An edit was refused. The message says why."""


def split_mapped(profile: DeviceProfile, key_ids) -> tuple:
    """(mapped, unmapped) key ids, each as the profile/layout spells them, in the given order, without duplicates."""
    mapped, unmapped, seen = [], [], set()
    for k in key_ids:
        f = k.casefold() if isinstance(k, str) else k
        if f in seen:
            continue
        seen.add(f)
        (mapped if profile.has_mapping(k) else unmapped).append(profile.mapping(k).key_id if profile.has_mapping(k) else k)
    return mapped, unmapped


def set_key_colors(scene: SceneModel, profile: DeviceProfile, key_ids, rgb) -> SceneModel:
    """Base-layer colour for every key in `key_ids`, as ONE edit. All keys must have an RGB mapping, otherwise nothing changes.
    Effect layers (and their configuration) are carried over untouched."""
    try:
        rgb = check_rgb(rgb)
    except ValueError as e:
        raise SceneOpError(str(e)) from None
    check_scene_for_profile(scene, profile)
    keys = list(key_ids)
    mapped, unmapped = split_mapped(profile, keys)
    if unmapped:
        raise SceneOpError(f"no RGB mapping for key(s) {unmapped}: not editable")
    if not mapped:
        raise SceneOpError("no keys to edit")
    base = scene.base
    try:
        for k in mapped:
            base = base.with_color(profile.led_for_key(k), rgb)
        return scene.with_base(base)
    except ModelError as e:
        raise SceneOpError(str(e)) from None


def clear_key_colors(scene: SceneModel, profile: DeviceProfile, key_ids) -> SceneModel:
    """Un-assign the base colour of the given mapped keys (they show the base default again), as ONE edit."""
    check_scene_for_profile(scene, profile)
    mapped, unmapped = split_mapped(profile, list(key_ids))
    if unmapped:
        raise SceneOpError(f"no RGB mapping for key(s) {unmapped}: not editable")
    base = scene.base
    for k in mapped:
        base = base.unassign(profile.led_for_key(k))
    return scene.with_base(base)
