"""LayerLight RGB engine (Step A foundation). Hardware-free: never import src.protocol, src.hid_device, src.rgb_buffer or a GUI."""
from .blend import BlendMode, blend_pixel, quantise_opacity
from .compositor import compose
from .effects import Effect, StaticColor
from .frame import EngineError, Frame, Rgb, check_rgb
from .layer import BaseLayer, EffectLayer, LayerStack

__all__ = ["BlendMode", "blend_pixel", "quantise_opacity", "compose", "Effect", "StaticColor", "EngineError", "Frame",
           "Rgb", "check_rgb", "BaseLayer", "EffectLayer", "LayerStack"]
