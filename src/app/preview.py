"""PreviewController: software preview of a scene as per-key colours. Uses the engine compositor and runtime; no Qt, no hardware.

`composite` shows the fully composited result (base + enabled effect layers, animated); `base` shows only the base layer, so the user can
see the per-key base colours independently of effects. Preview never opens a device or sends anything.

Animation: the controller owns the RUNTIME state (a PhaseClock, an AnimationClock, the preview time); none of it is part of a scene and none
is ever saved. `tick(scene, wall_dt)` advances it (the Step 2c GUI timer just calls this); `frame(scene)` renders the current moment;
`frame_at(scene, t)` renders any time value deterministically from the analytic phase (independent of the live clock; for tests/export).
Phase continuity: phases are keyed by layer id and integrate speed over time (see src/engine/runtime.py), so editing speed, palette,
opacity, blend mode, mask or effect settings never restarts an animation. A NEW or LOADED scene starts at phase 0: call `reset()` (or
`attach(session)` once, which does it automatically whenever the session replaces its scene).
Only keys with a verified RGB mapping have a colour; unmapped keys are simply absent from `key_colors` (nothing is invented for them).
"""
from __future__ import annotations

from ..devices import DeviceProfile
from ..engine import AnimationSettings, PhaseClock, RenderRuntime, compose
from ..models import SceneModel
from .animation import AnimationClock
from .positions import led_positions

MODES = ("composite", "base")


class PreviewController:
    def __init__(self, profile: DeviceProfile, mode: str = "composite", settings: AnimationSettings | None = None,
                 disabled_policy: str = "run", clock: AnimationClock | None = None):
        self.profile = profile
        self._mode = "composite"
        self.mode = mode
        self.settings = settings or AnimationSettings()
        self.positions = led_positions(profile)
        self.phase_clock = PhaseClock(self.settings, disabled_policy)
        self.clock = clock or AnimationClock()
        self.time = 0.0                          # animation seconds since the last reset (informational; phases drive the effects)
        self._stack_cache: tuple | None = None   # (scene, stack): scenes are immutable, so identity is enough

    # --- mode -------------------------------------------------------------------------------------------------
    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        if value not in MODES:
            raise ValueError(f"preview mode must be one of {MODES}, got {value!r}")
        self._mode = value

    # --- transport (play / pause / speed / reset) ---------------------------------------------------------------
    @property
    def playing(self) -> bool:
        return self.clock.playing

    def play(self) -> None:
        self.clock.play()

    def pause(self) -> None:
        self.clock.pause()

    def toggle(self) -> bool:
        return self.clock.toggle()

    @property
    def time_scale(self) -> float:
        return self.clock.time_scale

    @time_scale.setter
    def time_scale(self, v: float) -> None:
        self.clock.time_scale = v

    def reset(self) -> None:
        """Back to the start: every layer at phase 0, time 0. Play/pause state and preview speed are kept."""
        self.phase_clock.reset()
        self.time = 0.0

    def attach(self, session) -> None:
        """Reset the animation whenever `session` replaces its scene (new scene, load). Ordinary edits do not reset anything."""
        session.subscribe_scene_replaced(self.reset)

    # --- animation --------------------------------------------------------------------------------------------
    @staticmethod
    def has_animation(scene: SceneModel) -> bool:
        """True if some enabled layer is currently animated (an effect that moves, speed > 0). The GUI timer only needs to run then."""
        return any(layer.is_animated for layer in scene.layers)

    def _stack(self, scene: SceneModel):
        if self._stack_cache is None or self._stack_cache[0] is not scene:
            self._stack_cache = (scene, scene.to_stack())
        return self._stack_cache[1]

    def tick(self, scene: SceneModel, wall_dt: float) -> bool:
        """Advance the live animation by `wall_dt` real seconds. Returns True if the picture can have changed (so a repaint is needed)."""
        dt = self.clock.step(wall_dt)
        if dt <= 0.0:
            return False
        self.phase_clock.advance(self._stack(scene), dt)
        self.time += dt
        return self._mode == "composite" and self.has_animation(scene)

    # --- rendering --------------------------------------------------------------------------------------------
    def frame(self, scene: SceneModel):
        if self._mode != "composite":
            return scene.base.to_frame()
        return compose(self._stack(scene), self.time, self.phase_clock.runtime(self.positions))

    def frame_at(self, scene: SceneModel, t: float):
        """Deterministic render at animation time `t` (analytic phase = signed speed * t / base period); ignores the live clocks."""
        if self._mode != "composite":
            return scene.base.to_frame()
        return compose(self._stack(scene), t, RenderRuntime(self.settings, self.positions))

    def key_colors(self, scene: SceneModel) -> dict:
        """{key_id: (r, g, b)} for every key that has an RGB mapping. Unmapped keys have no colour to show."""
        return self.profile.key_colors_from_frame(self.frame(scene))

    def key_colors_at(self, scene: SceneModel, t: float) -> dict:
        return self.profile.key_colors_from_frame(self.frame_at(scene, t))
