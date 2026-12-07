"""LayerLight RGB engine. Hardware-free: never import src.protocol, src.hid_device, src.rgb_buffer or a GUI."""
from .animated import Breathing, ColourCycle, Gradient, Reactive, Wave
from .blend import BlendMode, blend_pixel, composite_pixel, quantise_opacity
from .catalog import EFFECT_TYPES, create_effect, effect_info, effect_names
from .colour import InterpolationMode
from .compositor import compose
from .effects import CoverageEffect, Effect, EffectOutput, StaticColor
from .frame import EngineError, Frame, Rgb, check_rgb
from .layer import BaseLayer, Direction, EffectLayer, LayerStack
from .params import EffectInfo, ParamSpec, validate_config
from .runtime import AnimationSettings, EventLog, KeyEvent, MAX_EVENTS, PhaseClock, RenderContext, RenderRuntime

__all__ = ["BlendMode", "blend_pixel", "composite_pixel", "quantise_opacity", "compose", "Effect", "CoverageEffect", "EffectOutput",
           "StaticColor", "Gradient", "Wave", "Breathing", "ColourCycle", "Reactive", "EventLog", "KeyEvent", "MAX_EVENTS", "EFFECT_TYPES", "create_effect", "effect_info",
           "effect_names", "EffectInfo", "ParamSpec", "validate_config", "InterpolationMode", "EngineError", "Frame", "Rgb",
           "check_rgb", "BaseLayer", "EffectLayer", "LayerStack", "Direction", "AnimationSettings", "PhaseClock", "RenderContext",
           "RenderRuntime"]
