"""LED positions for spatial effects, derived from the device profile's visual layout. Qt-free, hardware-free.

Only LEDs that have a verified RGB mapping AND a key in the layout get a position; every other LED is None, so spatial effects do not paint
it (decision D2: nothing is invented for unmapped keys). The position is the key's centre normalised by the layout bounds (0..1, y down).
It is a number handed to the engine for effect geometry only: it is never used to find an LED index or a buffer offset (the mapping does that).
"""
from __future__ import annotations

from ..devices import DeviceProfile


def layout_extent(profile: DeviceProfile) -> tuple:
    """(width, height) of the layout bounds in key units (1 = a standard key): turns normalised position differences into key distances."""
    layout = profile.layout
    if layout is None:
        return (1.0, 1.0)
    x0, y0, x1, y1 = layout.bounds
    return (float((x1 - x0) or 1.0), float((y1 - y0) or 1.0))


def led_positions(profile: DeviceProfile) -> tuple:
    layout = profile.layout
    if layout is None:
        return (None,) * profile.led_count
    x0, y0, x1, y1 = layout.bounds
    w, h = (x1 - x0) or 1.0, (y1 - y0) or 1.0
    out = [None] * profile.led_count
    for m in profile.mappings:
        if not layout.has_key(m.key_id):
            continue
        k = layout.key(m.key_id)
        out[m.led_index] = (min(1.0, max(0.0, (k.x + k.width / 2 - x0) / w)), min(1.0, max(0.0, (k.y + k.height / 2 - y0) / h)))
    return tuple(out)
