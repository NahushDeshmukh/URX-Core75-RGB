"""Registry of known device profiles (data, like the effect-type registry). A scene's `device_layout` id is checked against it."""
from __future__ import annotations

from .device_profile import DeviceProfile
from .layout import DeviceProfileError

_PROFILES: dict[str, DeviceProfile] = {}


def register_profile(profile: DeviceProfile, *, replace: bool = False) -> None:
    if not isinstance(profile, DeviceProfile):
        raise DeviceProfileError("not a DeviceProfile")
    if profile.profile_id in _PROFILES and not replace:
        raise DeviceProfileError(f"device profile {profile.profile_id!r} is already registered")
    _PROFILES[profile.profile_id] = profile


def unregister_profile(profile_id: str) -> None:
    _PROFILES.pop(profile_id, None)


def get_profile(profile_id: str) -> DeviceProfile:
    try:
        return _PROFILES[profile_id]
    except (KeyError, TypeError):
        raise DeviceProfileError(f"unknown device profile {profile_id!r} (registered: {registered_profile_ids()})") from None


def registered_profile_ids() -> tuple:
    return tuple(sorted(_PROFILES))
