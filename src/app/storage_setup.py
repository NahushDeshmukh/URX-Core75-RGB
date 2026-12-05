"""The application's default SceneStorage: standard app-data folder + device-layout validation.

Wiring lives here so that src/storage stays independent of src/devices (and of any hardware code). Device-neutral scenes
(no device_layout) are always accepted; a scene that names a device_layout must name a registered profile with a matching LED count.
This module opens no device, sends nothing and applies nothing to a keyboard.
"""
from __future__ import annotations

from ..devices import default_scene_check
from ..storage import SceneStorage


def default_scene_storage(directory=None, **kw) -> SceneStorage:
    """SceneStorage with `default_scene_check` enabled. directory=None -> the per-user default folder (tests pass their own)."""
    return SceneStorage(directory, scene_check=default_scene_check, **kw)
