"""Compositor: base layer + active effect layers -> ONE final Frame. Works with no keyboard and no GUI.

Algorithm (ARCHITECTURE section 5, simplified; no hardware step):
  1. start from the base frame (the base layer always exists and is always rendered)
  2. for each ENABLED effect layer, bottom to top:
       frame_l = layer.effect.render(t, led_count)       (must have exactly led_count LEDs)
       for each LED in the layer's mask (or all LEDs): pixel = blend_pixel(mode, current, frame_l[led], opacity_q)
  3. return the Frame. Inputs are never mutated.
"""
from __future__ import annotations

from .blend import blend_pixel
from .frame import EngineError, Frame
from .layer import LayerStack


def compose(stack: LayerStack, t: float = 0.0) -> Frame:
    n = stack.led_count
    out = bytearray(stack.base.frame.data)
    for layer in stack.layers:
        if not layer.enabled:
            continue
        if layer.mask is not None and any(i >= n for i in layer.mask):
            raise EngineError(f"layer {layer.layer_id!r} mask has an LED index >= {n}")
        src = layer.effect.render(t, n)
        if not isinstance(src, Frame) or src.led_count != n:
            raise EngineError(f"effect of layer {layer.layer_id!r} returned a frame with the wrong LED count")
        q = layer.opacity_q
        for led in (range(n) if layer.mask is None else sorted(layer.mask)):
            o = led * 3
            out[o:o + 3] = bytes(blend_pixel(layer.blend_mode, tuple(out[o:o + 3]), tuple(src.data[o:o + 3]), q))
    return Frame(bytes(out))
