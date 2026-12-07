"""Render-time inputs that are NOT part of a saved scene: animation settings, LED positions, runtime phase, simulated events.

Persistent configuration (what the user saved) lives in the layer/scene models. Everything here is transient runtime state and is never
serialised (user requirement 2026-12-07). The engine stays device- and Qt-free: positions are plain numbers.

PHASE POLICY (user requirement: animation continuity)
  An effect never sees seconds; it sees a PHASE measured in cycles. `PhaseClock` integrates it:
      phase += direction_sign * layer.speed * dt / settings.base_period_s          (dt already includes any preview speed-up)
  Consequences, all by construction (and tested):
    * changing SPEED changes only the rate of future advance: the current visual phase is kept (no jump, no restart);
    * changing PALETTE, OPACITY, BLEND MODE, MASK or any effect parameter does not touch the phase: no restart;
    * changing DIRECTION flips the sign of future advance from the CURRENT phase: the pattern continues from where it is, now
      moving the other way (no jump);
    * speed 0 freezes the phase where it is (it is not reset to 0);
    * DISABLED layers: policy "run" (default) keeps advancing while disabled, so a re-enabled layer is in sync with the others
      and is not restarted; policy "freeze" holds the phase while disabled and resumes from there;
    * a NEW layer (an id the clock has not seen) starts at phase 0; a removed layer's phase is dropped (undoing a removal therefore
      starts that layer at phase 0 again);
    * `reset()` sets every phase to 0.

SIMULATED KEY EVENTS (Step 2d, preview only)
  A `KeyEvent` is (LED index, press time on the ANIMATION clock, sequence number). The `EventLog` is mutable runtime state owned by the
  preview, exactly like the PhaseClock: never saved, cleared on reset. Because event times are animation-clock seconds, a paused preview
  freezes every fade and a preview speed-up shortens them; no extra rule is needed. The log holds at most `MAX_EVENTS` events (the oldest
  are dropped first). Nothing here reads a real keyboard: events only come from explicit `press` calls.
  Without a runtime (`compose(stack, t)` alone) the phase is the analytic value direction_sign * speed * t / base_period_s, which is
  deterministic in t; this is what tests and any offline export use.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from .colour import InterpolationMode
from .frame import EngineError

DEFAULT_BASE_PERIOD_S = 4.0       # user decision D4: one cycle per 4 s at speed 1.0
DEFAULT_PREVIEW_FPS = 30          # user decision D4 (used by the preview loop, not by effects)
DISABLED_POLICIES = ("run", "freeze")


@dataclass(frozen=True)
class AnimationSettings:
    """The configurable defaults (D4). Effects read them from the render context; none is hard-coded inside an effect."""
    base_period_s: float = DEFAULT_BASE_PERIOD_S
    preview_fps: int = DEFAULT_PREVIEW_FPS
    interpolation: InterpolationMode = InterpolationMode.SRGB_INTEGER

    def __post_init__(self):
        if type(self.base_period_s) not in (int, float) or not math.isfinite(self.base_period_s) or self.base_period_s <= 0:
            raise EngineError(f"base_period_s must be a positive number, got {self.base_period_s!r}")
        if type(self.preview_fps) is not int or not 1 <= self.preview_fps <= 240:
            raise EngineError(f"preview_fps must be an integer 1..240, got {self.preview_fps!r}")
        object.__setattr__(self, "interpolation", InterpolationMode(self.interpolation))


MAX_EVENTS = 64


@dataclass(frozen=True)
class KeyEvent:
    """One simulated key press: which LED, when (animation seconds), and its running number (steps a palette per press)."""
    led: int
    t: float
    seq: int = 0

    def __post_init__(self):
        if type(self.led) is not int or self.led < 0:
            raise EngineError(f"event LED must be a non-negative integer, got {self.led!r}")
        if type(self.t) not in (int, float) or not math.isfinite(self.t):
            raise EngineError(f"event time must be a finite number, got {self.t!r}")
        if type(self.seq) is not int or self.seq < 0:
            raise EngineError(f"event sequence must be a non-negative integer, got {self.seq!r}")


class EventLog:
    """Bounded list of simulated key events (oldest dropped first once `limit` is exceeded). Runtime state; never serialised."""

    def __init__(self, limit: int = MAX_EVENTS):
        if type(limit) is not int or limit < 1:
            raise EngineError(f"event limit must be a positive integer, got {limit!r}")
        self.limit = limit
        self._events: list[KeyEvent] = []
        self._next_seq = 0

    @property
    def events(self) -> tuple:
        return tuple(self._events)

    def __len__(self) -> int:
        return len(self._events)

    def press(self, led: int, t: float) -> KeyEvent:
        ev = KeyEvent(led, t, self._next_seq)
        self._next_seq += 1
        self._events.append(ev)
        if len(self._events) > self.limit:
            del self._events[:len(self._events) - self.limit]
        return ev

    def prune(self, t: float, max_age: float) -> int:
        """Drop events that have lived `max_age` animation seconds or more (their coverage is 0 anyway). Returns how many."""
        keep = [e for e in self._events if t - e.t < max_age]
        dropped = len(self._events) - len(keep)
        self._events = keep
        return dropped

    def clear(self) -> None:
        self._events.clear()
        self._next_seq = 0


@dataclass(frozen=True)
class RenderRuntime:
    """Everything transient one `compose` call may use.

    positions: per LED, (x, y) normalised to 0..1 (0,0 = top-left) or None for an LED with no known position; None = no positions at all.
    phases:    {layer_id: phase in cycles} from a PhaseClock; None = analytic phase from t. A layer missing from a given mapping is at 0.
    events:    simulated input events (KeyEvent; used by the reactive effect, Step 2d); empty when nothing was pressed.
    extent:    (width, height) of the positions' bounding box in KEY UNITS (1 = a standard key), so effects can measure distances in keys.
    """
    settings: AnimationSettings = field(default_factory=AnimationSettings)
    positions: tuple | None = None
    phases: Mapping | None = None
    events: tuple = ()
    extent: tuple = (1.0, 1.0)

    def __post_init__(self):
        if self.positions is not None:
            pos = tuple(self.positions)
            for i, p in enumerate(pos):
                if p is None:
                    continue
                try:
                    x, y = p
                except (TypeError, ValueError):
                    raise EngineError(f"position {i} must be (x, y) or None, got {p!r}") from None
                if any(type(v) not in (int, float) or not math.isfinite(v) or not 0.0 <= v <= 1.0 for v in (x, y)):
                    raise EngineError(f"position {i} must be two numbers in 0..1, got {p!r}")
            object.__setattr__(self, "positions", pos)
        if self.phases is not None:
            object.__setattr__(self, "phases", MappingProxyType(dict(self.phases)))
        object.__setattr__(self, "events", tuple(self.events))
        ext = tuple(self.extent)
        if len(ext) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in ext):
            raise EngineError(f"extent must be two positive numbers, got {self.extent!r}")
        object.__setattr__(self, "extent", (float(ext[0]), float(ext[1])))


@dataclass(frozen=True)
class RenderContext:
    """What one effect receives for one frame."""
    t: float                              # seconds on the animation clock (informational; effects animate from `phase`)
    led_count: int
    phase: float = 0.0                    # cycles; 1.0 = one full period of this layer at its own speed
    positions: tuple | None = None
    events: tuple = ()
    settings: AnimationSettings = field(default_factory=AnimationSettings)
    extent: tuple = (1.0, 1.0)
    mask: frozenset | None = None         # LEDs this layer may paint (None = every LED); the compositor fills it in per layer

    @classmethod
    def simple(cls, t: float, led_count: int) -> "RenderContext":
        """Context for the plain `Effect.render(t, led_count)` entry point: speed 1.0, forward, no positions."""
        return cls(t, led_count, phase=t / DEFAULT_BASE_PERIOD_S)


class PhaseClock:
    """Mutable runtime phase state (one float per layer id). Lives in the preview controller, never in a scene."""

    def __init__(self, settings: AnimationSettings | None = None, disabled_policy: str = "run"):
        if disabled_policy not in DISABLED_POLICIES:
            raise EngineError(f"disabled_policy must be one of {DISABLED_POLICIES}, got {disabled_policy!r}")
        self.settings = settings or AnimationSettings()
        self.disabled_policy = disabled_policy
        self._phase: dict[str, float] = {}

    @property
    def phases(self) -> Mapping:
        return MappingProxyType(dict(self._phase))

    def advance(self, stack, dt: float) -> None:
        """Move every layer's phase on by `dt` seconds (>= 0, already scaled by any preview speed)."""
        if type(dt) not in (int, float) or not math.isfinite(dt) or dt < 0:
            raise EngineError(f"dt must be a finite number >= 0, got {dt!r}")
        live = {l.layer_id for l in stack.layers}
        for gone in set(self._phase) - live:
            del self._phase[gone]
        for layer in stack.layers:
            cur = self._phase.get(layer.layer_id, 0.0)
            if layer.enabled or self.disabled_policy == "run":
                cur += layer.signed_speed * dt / self.settings.base_period_s
            self._phase[layer.layer_id] = cur

    def reset(self) -> None:
        self._phase.clear()

    def runtime(self, positions: tuple | None = None, events: tuple = (), extent: tuple = (1.0, 1.0)) -> RenderRuntime:
        return RenderRuntime(self.settings, positions, self.phases, events, extent)
