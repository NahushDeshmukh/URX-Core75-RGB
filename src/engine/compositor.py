"""Compositor: base layer + active effect layers -> ONE final Frame. Works with no keyboard and no GUI.

Algorithm (ARCHITECTURE section 5; no hardware step):
  1. start from the base frame (the base layer always exists and is always rendered)
  2. for each ENABLED effect layer, bottom to top:
       out = layer.effect.render_rgba(ctx)      ctx = (t, led_count, this layer's phase, positions, events, settings)
       for each LED the layer's mask admits (all LEDs if no mask), in this order:
           skip if the effect's coverage there is 0
           pixel = composite_pixel(blend_mode, pixel, effect colour, layer opacity, coverage)     (exact formula: blend.py)
  3. return the Frame. Inputs are never mutated.
The phase of a layer comes from `runtime.phases` (a PhaseClock) when given (a layer missing from it is at phase 0), otherwise it is the
analytic signed_speed * t / base_period_s (see runtime.py for the whole phase policy). Disabled layers are skipped entirely.
"""
from __future__ import annotations

from .blend import composite_pixel
from .effects import EffectOutput
from .frame import EngineError, Frame
from .layer import LayerStack
from .runtime import RenderContext, RenderRuntime

_DEFAULT_RUNTIME = RenderRuntime()


def compose(stack: LayerStack, t: float = 0.0, runtime: RenderRuntime | None = None) -> Frame:
    rt = runtime or _DEFAULT_RUNTIME
    n = stack.led_count
    if rt.positions is not None and len(rt.positions) != n:
        raise EngineError(f"runtime has {len(rt.positions)} LED positions for a {n}-LED stack")
    out = bytearray(stack.base.frame.data)
    for layer in stack.layers:
        if not layer.enabled:
            continue
        if layer.mask is not None and any(i >= n for i in layer.mask):
            raise EngineError(f"layer {layer.layer_id!r} mask has an LED index >= {n}")
        if rt.phases is not None:
            phase = rt.phases.get(layer.layer_id, 0.0)
        else:
            phase = layer.signed_speed * t / rt.settings.base_period_s
        res = layer.effect.render_rgba(RenderContext(t, n, phase, rt.positions, rt.events, rt.settings, rt.extent, layer.mask))
        src = res.frame if isinstance(res, EffectOutput) else None
        if not isinstance(src, Frame) or src.led_count != n:
            raise EngineError(f"effect of layer {layer.layer_id!r} returned a frame with the wrong LED count")
        alpha = res.alpha
        if alpha is not None and len(alpha) != n:
            raise EngineError(f"effect of layer {layer.layer_id!r} returned coverage with the wrong LED count")
        q = layer.opacity_q
        for led in (range(n) if layer.mask is None else sorted(layer.mask)):
            c = 255 if alpha is None else alpha[led]
            if c == 0:
                continue
            o = led * 3
            out[o:o + 3] = bytes(composite_pixel(layer.blend_mode, tuple(out[o:o + 3]), tuple(src.data[o:o + 3]), q, c))
    return Frame(bytes(out))
