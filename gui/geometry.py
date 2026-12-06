"""Pure view geometry for the keyboard drawing (no Qt): layout key units -> pixels, scaling on resize, hit testing.

Nothing here knows about LEDs, offsets or hardware: it only turns the visual layout (key units) into screen rectangles.
"""
from __future__ import annotations

from dataclasses import dataclass

CASE_PAD = 0.45        # keyboard case margin around the keys, in key units
KEY_INSET = 0.06       # visible gap between neighbouring keys, in key units (per side)
MARGIN_PX = 14         # empty space around the case inside the widget


@dataclass(frozen=True)
class ViewTransform:
    scale: float       # pixels per key unit
    ox: float          # pixel position of key-unit x = 0
    oy: float

    def to_px(self, x: float, y: float) -> tuple:
        return self.ox + x * self.scale, self.oy + y * self.scale

    def to_units(self, px: float, py: float) -> tuple:
        return (px - self.ox) / self.scale, (py - self.oy) / self.scale


def padded(bounds: tuple, pad: float = CASE_PAD) -> tuple:
    x0, y0, x1, y1 = bounds
    return x0 - pad, y0 - pad, x1 + pad, y1 + pad


def fit_transform(bounds: tuple, width: float, height: float, pad: float = CASE_PAD, margin: float = MARGIN_PX) -> ViewTransform:
    """Largest uniform scale that fits the padded layout bounds in the widget, centred. Aspect ratio is always preserved."""
    x0, y0, x1, y1 = padded(bounds, pad)
    bw, bh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    aw, ah = max(width - 2 * margin, 1.0), max(height - 2 * margin, 1.0)
    scale = min(aw / bw, ah / bh)
    ox = (width - bw * scale) / 2 - x0 * scale
    oy = (height - bh * scale) / 2 - y0 * scale
    return ViewTransform(scale, ox, oy)


def rect_px(t: ViewTransform, x: float, y: float, w: float, h: float, inset: float = 0.0) -> tuple:
    """(left, top, width, height) in pixels of a key-unit rectangle, shrunk by `inset` key units on every side."""
    l, tp = t.to_px(x + inset, y + inset)
    return l, tp, max((w - 2 * inset) * t.scale, 0.0), max((h - 2 * inset) * t.scale, 0.0)


def hit_test(keys, t: ViewTransform, px: float, py: float, inset: float = KEY_INSET):
    """key_id of the key under the pixel, or None. Only keys are hit (never layout elements such as the knob)."""
    ux, uy = t.to_units(px, py)
    for k in keys:
        if k.x + inset <= ux <= k.x + k.width - inset and k.y + inset <= uy <= k.y + k.height - inset:
            return k.key_id
    return None
