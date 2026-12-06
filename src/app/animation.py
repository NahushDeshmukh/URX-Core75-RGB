"""AnimationClock: play / pause / preview speed for the software preview. Pure Python (no Qt, no timer, no hardware).

The GUI timer (Step 2c) only measures wall-clock seconds between ticks and calls `step(wall_dt)`; all policy lives here so it is testable.
  * paused: step() returns 0 (nothing advances, nothing is lost);
  * preview time scale multiplies the elapsed time (0.1x .. 16x). It is a PREVIEW control, separate from each layer's saved `speed`;
  * one tick never advances more than `max_step_s` of wall time, so a stalled GUI (window drag, debugger) does not make animations jump.
"""
from __future__ import annotations

import math

MAX_TIME_SCALE = 16.0
MIN_TIME_SCALE = 0.1
DEFAULT_MAX_STEP_S = 0.25


class AnimationClock:
    def __init__(self, time_scale: float = 1.0, max_step_s: float = DEFAULT_MAX_STEP_S, playing: bool = True):
        self._scale = 1.0
        self.max_step_s = self._check_step(max_step_s)
        self.time_scale = time_scale
        self.playing = bool(playing)

    @staticmethod
    def _check_step(v) -> float:
        if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
            raise ValueError(f"max_step_s must be a positive number, got {v!r}")
        return float(v)

    @property
    def time_scale(self) -> float:
        return self._scale

    @time_scale.setter
    def time_scale(self, v: float) -> None:
        if type(v) not in (int, float) or not math.isfinite(v) or not MIN_TIME_SCALE <= v <= MAX_TIME_SCALE:
            raise ValueError(f"time_scale must be a number in {MIN_TIME_SCALE}..{MAX_TIME_SCALE}, got {v!r}")
        self._scale = float(v)

    def play(self) -> None:
        self.playing = True

    def pause(self) -> None:
        self.playing = False

    def toggle(self) -> bool:
        self.playing = not self.playing
        return self.playing

    def step(self, wall_dt: float) -> float:
        """Animation seconds to advance for `wall_dt` real seconds (0 while paused)."""
        if type(wall_dt) not in (int, float) or not math.isfinite(wall_dt) or wall_dt < 0:
            raise ValueError(f"wall_dt must be a finite number >= 0, got {wall_dt!r}")
        return min(wall_dt, self.max_step_s) * self._scale if self.playing else 0.0
