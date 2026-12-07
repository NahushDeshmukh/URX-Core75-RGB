"""LayerLight application layer (hardware-free, Qt-free): editor state, scene operations, preview, storage wiring.
The GUI (top-level gui/ package) only displays this state."""
from .animation import AnimationClock
from .color_input import ColorInputError, format_hex, parse_color_text, parse_hex, parse_rgb
from .editor import ApplyResult, BASE_LAYER, EditorError, EditorSession
from .palette_ops import PRESETS, PaletteError, add_color, can_add, can_remove, move_color, preset, remove_color, sample_strip, set_color
from .positions import led_positions
from .preview import MODES, PreviewController
from .scene_ops import SceneOpError, clear_key_colors, set_key_colors, split_mapped
from .storage_setup import default_scene_storage

__all__ = ["PRESETS", "PaletteError", "add_color", "can_add", "can_remove", "move_color", "preset", "remove_color", "sample_strip", "set_color", "AnimationClock", "led_positions", "ColorInputError", "format_hex", "parse_color_text", "parse_hex", "parse_rgb", "ApplyResult", "BASE_LAYER", "EditorError",
           "EditorSession", "MODES", "PreviewController", "SceneOpError", "clear_key_colors", "set_key_colors", "split_mapped",
           "default_scene_storage"]
