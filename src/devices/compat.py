"""Scene <-> device compatibility. Pure checks and conversions: nothing is sent anywhere and no scene is applied to a keyboard.

A scene's `device_layout` stays an optional id. When present it must name a registered profile, and the scene's LED count must
match that profile. `default_scene_check` can be passed to SceneStorage(scene_check=...) to enforce this on save and load.
"""
from __future__ import annotations

from ..models.scene import SceneModel
from .device_profile import DeviceProfile
from .layout import DeviceProfileError
from .registry import get_profile


def check_scene_for_profile(scene: SceneModel, profile: DeviceProfile) -> None:
    if scene.led_count != profile.led_count:
        raise DeviceProfileError(f"scene has {scene.led_count} LEDs but device profile {profile.profile_id!r} has {profile.led_count}")
    if scene.device_layout is not None and scene.device_layout != profile.profile_id:
        raise DeviceProfileError(f"scene targets device layout {scene.device_layout!r}, not {profile.profile_id!r}")


def default_scene_check(scene: SceneModel) -> None:
    """A scene without device_layout is device-neutral (always fine). Otherwise the id must be registered and compatible."""
    if scene.device_layout is None:
        return
    check_scene_for_profile(scene, get_profile(scene.device_layout))


def scene_key_colors(scene: SceneModel, profile: DeviceProfile, t: float = 0.0, *, only_confirmed: bool = False) -> dict:
    """Render the scene with the engine and read back the colour of each mapped key (preview data; no hardware involved)."""
    check_scene_for_profile(scene, profile)
    return profile.key_colors_from_frame(scene.render(t), only_confirmed=only_confirmed)
