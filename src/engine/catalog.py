"""The built-in effect types, by registry name. The scene layer (src/models) registers its effect types from here in Step 2b."""
from __future__ import annotations

from .animated import Breathing, ColourCycle, Gradient, Reactive, Wave
from .effects import Effect, StaticColor
from .frame import EngineError
from .params import EffectInfo

EFFECT_TYPES: dict[str, type] = {c.kind: c for c in (StaticColor, Gradient, Wave, Breathing, ColourCycle, Reactive)}


def effect_names() -> list[str]:
    return list(EFFECT_TYPES)               # display order: static first


def effect_info(name: str) -> EffectInfo:
    try:
        return EFFECT_TYPES[name].info
    except KeyError:
        raise EngineError(f"unknown effect type {name!r} (known: {', '.join(EFFECT_TYPES)})") from None


def create_effect(name: str, palette=(), config=None) -> Effect:
    """Validated effect instance. Empty palette = the type's default palette; config is validated and completed with defaults."""
    effect_info(name)
    return EFFECT_TYPES[name].create(palette, config)
