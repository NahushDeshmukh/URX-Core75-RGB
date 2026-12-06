"""LayerLight device profiles (Step C): physical keys <-> LED indices <-> RGB buffer offsets, plus a separate visual layout.
Hardware-free. Importing this package registers the URX Core75 SE profile."""
from .compat import check_scene_for_profile, default_scene_check, scene_key_colors
from .device_profile import (BufferTranslation, Confidence, DeviceProfile, KeyMapping, LinearRgbTranslation, TableTranslation)
from .layout import (DeviceProfileError, KeyboardLayout, LayoutElement, LayoutKey, check_key_id, layout_from_dict, layout_to_dict, load_layout)
from .registry import get_profile, register_profile, registered_profile_ids, unregister_profile
from .urx_core75_se import PROFILE_ID as URX_CORE75_SE_ID, build_urx_core75_se_profile

register_profile(build_urx_core75_se_profile())

__all__ = ["BufferTranslation", "LinearRgbTranslation", "TableTranslation", "check_scene_for_profile", "default_scene_check", "scene_key_colors", "Confidence", "DeviceProfile", "KeyMapping",
           "DeviceProfileError", "KeyboardLayout", "LayoutElement", "LayoutKey", "check_key_id", "layout_from_dict", "layout_to_dict", "load_layout",
           "get_profile", "register_profile", "registered_profile_ids", "unregister_profile", "URX_CORE75_SE_ID",
           "build_urx_core75_se_profile"]
