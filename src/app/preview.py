"""PreviewController: software preview of a scene as per-key colours. Uses the engine compositor and runtime; no Qt, no hardware.

`composite` shows the fully composited result (base + enabled effect layers, animated); `base` shows only the base layer, so the user can
see the per-key base colours independently of effects. Preview never opens a device or sends anything.

Animation: the controller owns the RUNTIME state (a PhaseClock, an AnimationClock, the preview time); none of it is part of a scene and none
is ever saved. `tick(scene, wall_dt)` advances it (the Step 2c GUI timer just calls this); `frame(scene)` renders the current moment;
`frame_at(scene, t)` renders any time value deterministically from the analytic phase (independent of the live clock; for tests/export).
Phase continuity: phases are keyed by layer id and integrate speed over time (see src/engine/runtime.py), so editing speed, palette,
opacity, blend mode, mask or effect settings never restarts an animation. A NEW or LOADED scene starts at phase 0: call `reset()` (or
`attach(session)` once, which does it automatically whenever the session replaces its scene).
Simulated key presses (Step 2d): `press_key(scene, key_id)` records a KeyEvent (LED + animation time) in the controller's EventLog, but only
when the scene has an enabled reactive layer and the key has an RGB mapping. It does NOT need the timer to be running: the event is
stored and `needs_ticks(scene)` becomes true, which is the GUI timer's cue to start; `tick` prunes expired events and `needs_ticks`
falls back to false, which stops the timer again. Events are runtime state (never in a scene), cleared by `reset()` and dropped as soon as
no enabled reactive layer remains. Nothing here reads a real keyboard.
Only keys with a verified RGB mapping have a colour; unmapped keys are simply absent from `key_colors` (nothing is invented for them).
"""
from __future__ import annotations

from ..devices import DeviceProfile
from ..engine import AnimationSettings, EventLog, PhaseClock, RenderRuntime, compose
from ..models import SceneModel
from .animation import AnimationClock
from .positions import layout_extent, led_positions

MODES = ("composite", "base")


class PreviewController:
    def __init__(self, profile: DeviceProfile, mode: str = "composite", settings: AnimationSettings | None = None,
                 disabled_policy: str = "run", clock: AnimationClock | None = None):
        self.profile = profile
        self._mode = "composite"
        self.mode = mode
        self.settings = settings or AnimationSettings()
        self.positions = led_positions(profile)
        self.extent = layout_extent(profile)
        self.events = EventLog()                 # simulated key presses (runtime state, never saved)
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
        self.events.clear()
        self.time = 0.0

    def attach(self, session) -> None:
        """Reset the animation whenever `session` replaces its scene (new scene, load). Ordinary edits do not reset anything."""
        session.subscribe_scene_replaced(self.reset)
        session.subscribe(lambda: self._drop_orphan_events(session.scene))     # after any edit, undo or redo

    # --- animation --------------------------------------------------------------------------------------------
    @staticmethod
    def has_animation(scene: SceneModel) -> bool:
        """True if some enabled layer is currently animated (an effect that moves, speed > 0). The GUI timer only needs to run then."""
        return any(layer.is_animated for layer in scene.layers)

    # --- simulated key presses ----------------------------------------------------------------------------------
    @staticmethod
    def reactive_layers(scene: SceneModel) -> list:
        """Enabled reactive layers (they are the only layers that react to simulated presses)."""
        return [l for l in scene.layers if l.enabled and l.effect_type == "reactive"]

    def can_press(self, scene: SceneModel) -> bool:
        return bool(self.reactive_layers(scene))

    def press_rejection(self, scene: SceneModel, key_id: str) -> str | None:
        """Why a press of `key_id` would be refused, or None if it would be accepted: 'no_layer' (no enabled reactive layer),
        'unmapped' (the key has no RGB mapping, so it has no LED) or 'masked' (the key is outside the mask of every enabled reactive layer)."""
        layers = self.reactive_layers(scene)
        if not layers:
            return "no_layer"
        if not self.profile.has_mapping(key_id):
            return "unmapped"
        led = self.profile.mapping(key_id).led_index
        if not any(l.mask is None or led in l.mask for l in layers):
            return "masked"
        return None

    def press_key(self, scene: SceneModel, key_id: str) -> bool:
        """Record a simulated press of `key_id` now. False (nothing recorded) when `press_rejection` gives a reason: no enabled reactive
        layer, a key without an RGB mapping, or a key outside every reactive layer's mask. Works while paused (the flash is stored at the
        frozen time and fades once playback resumes)."""
        if self.press_rejection(scene, key_id) is not None:
            return False
        self.events.press(self.profile.mapping(key_id).led_index, self.time)
        return True

    def _drop_orphan_events(self, scene: SceneModel) -> None:
        """Events belong to the enabled reactive layers: when the last one is removed or disabled (also by undo/redo) they are cleared at once.
        Any other edit (settings, palette, mask, other layers, undo or redo of those) leaves the events alone."""
        if len(self.events) and not self.can_press(scene):
            self.events.clear()

    def has_live_events(self, scene: SceneModel) -> bool:
        return len(self.events) > 0 and self.can_press(scene)

    def needs_ticks(self, scene: SceneModel) -> bool:
        """True if the picture can change by itself: a moving effect, or a reactive flash that is still fading."""
        return self.has_animation(scene) or self.has_live_events(scene)

    def _expire_events(self, scene: SceneModel) -> None:
        layers = self.reactive_layers(scene)
        if not layers:
            self.events.clear()
            return
        life = max(l.config["fade_seconds"] for l in layers)          # the longest fade among enabled reactive layers
        self.events.prune(self.time, life)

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
        had_events = len(self.events) > 0                  # the frame that clears the last flash must still be repainted
        self._expire_events(scene)
        return self._mode == "composite" and (self.has_animation(scene) or had_events)

    # --- rendering --------------------------------------------------------------------------------------------
    def frame(self, scene: SceneModel):
        if self._mode != "composite":
            return scene.base.to_frame()
        return compose(self._stack(scene), self.time, self.phase_clock.runtime(self.positions, self.events.events, self.extent))

    def frame_at(self, scene: SceneModel, t: float):
        """Deterministic render at animation time `t` (analytic phase = signed speed * t / base period); ignores the live clocks."""
        if self._mode != "composite":
            return scene.base.to_frame()
        return compose(self._stack(scene), t, RenderRuntime(self.settings, self.positions, None, self.events.events, self.extent))

    def key_colors(self, scene: SceneModel) -> dict:
        """{key_id: (r, g, b)} for every key that has an RGB mapping. Unmapped keys have no colour to show."""
        return self.profile.key_colors_from_frame(self.frame(scene))

    def key_colors_at(self, scene: SceneModel, t: float) -> dict:
        return self.profile.key_colors_from_frame(self.frame_at(scene, t))
