"""PreviewController: software preview of a scene as per-key colours. Uses the existing engine compositor; no Qt, no hardware.

`composite` shows the fully composited result (base + enabled effect layers); `base` shows only the base layer, so the user can see
the per-key base colours independently of effects. Preview never opens a device or sends anything.
"""
from __future__ import annotations

from ..devices import DeviceProfile
from ..models import SceneModel

MODES = ("composite", "base")


class PreviewController:
    def __init__(self, profile: DeviceProfile, mode: str = "composite"):
        self.profile = profile
        self._mode = "composite"
        self.mode = mode
        self.time = 0.0

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        if value not in MODES:
            raise ValueError(f"preview mode must be one of {MODES}, got {value!r}")
        self._mode = value

    def frame(self, scene: SceneModel):
        return scene.render(self.time) if self._mode == "composite" else scene.base.to_frame()

    def key_colors(self, scene: SceneModel) -> dict:
        """{key_id: (r, g, b)} for every key that has an RGB mapping. Unmapped keys have no colour to show."""
        return self.profile.key_colors_from_frame(self.frame(scene))
