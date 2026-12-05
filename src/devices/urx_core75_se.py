"""The URX Core75 SE profile. Mapping evidence is NOT restated here: it is read from src/key_mapping.py (the validated source,
which mirrors docs/key_mapping.md), so a promotion made there is the only place a confidence can change.

Confirmed (USER-REPORTED physical observation, see each mapping's evidence): Esc, A, S. Every other mapped key is capture-supported
only. No other key is mapped: the rest of the keyboard is deliberately absent, not guessed. Visual positions come from
layouts/urx_core75_se.json, which is currently empty (no verified positions).
"""
from __future__ import annotations

from pathlib import Path

from .. import key_mapping
from .device_profile import Confidence, DeviceProfile, KeyMapping, LinearRgbTranslation
from .layout import load_layout

PROFILE_ID = "urx_core75_se"
LED_COUNT = 128                 # 384-byte RGB buffer / 3 (src/protocol.py RGB_LEN; cross-checked by a test)
LAYOUT_PATH = Path(__file__).resolve().parent / "layouts" / "urx_core75_se.json"


def build_urx_core75_se_profile() -> DeviceProfile:
    maps = [KeyMapping(k.name, k.led, k.offset,
                       Confidence.PHYSICALLY_CONFIRMED if k.physically_confirmed else Confidence.CAPTURE_SUPPORTED,
                       k.evidence) for k in key_mapping.KEYS.values()]
    maps.sort(key=lambda m: m.buffer_offset)
    # URX-specific rule, enforced here (not universal): LED index = buffer offset / 3.
    return DeviceProfile(PROFILE_ID, "URX Core75 SE", LED_COUNT, tuple(maps), load_layout(LAYOUT_PATH), LinearRgbTranslation(3))
