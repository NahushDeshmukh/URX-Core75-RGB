"""PreviewDriver: the ONLY place the GUI owns a timer. It feeds real elapsed time into the existing PreviewController (which owns the
AnimationClock and PhaseClock); it keeps no animation clock of its own.

Timer policy
  * runs only while the preview is PLAYING, shows the composite, and an enabled layer actually moves (`PreviewController.has_animation`);
  * `sync()` re-evaluates that after every state change (edit, undo, transient drag, play/pause, preview mode) and starts/stops the QTimer;
  * when it (re)starts, the reference time is taken NOW, so time spent paused or idle is never accumulated;
  * elapsed time is measured with a monotonic clock per tick and handed to `PreviewController.tick`, whose AnimationClock caps one step
    (a stalled GUI cannot make an animation jump) and applies the preview speed;
  * a tick repaints only what changed (`on_frame` -> KeyboardWidget.refresh_colors); it never rebuilds panels or widgets;
  * `shutdown()` stops the timer for good (called when the window closes).
The interval is 1000 / settings.preview_fps ms (30 fps by default, user decision D4; configurable through AnimationSettings).
"""
from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Qt

from src.app import EditorSession, PreviewController


class PreviewDriver(QObject):
    def __init__(self, session: EditorSession, preview: PreviewController, on_frame: Callable[[], None], parent=None,
                 now: Callable[[], float] = time.perf_counter):
        super().__init__(parent)
        self.session, self.preview, self.on_frame, self._now = session, preview, on_frame, now
        self._last: float | None = None
        self._closed = False
        self.ticks = 0                                           # timer ticks handled since start (diagnostics / tests)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(round(1000 / preview.settings.preview_fps))
        self.timer.timeout.connect(self._on_timeout)

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    def should_run(self) -> bool:
        p = self.preview
        return (not self._closed) and p.playing and p.mode == "composite" and p.has_animation(self.session.display_scene)

    def sync(self) -> None:
        """Start or stop the timer to match the state (idempotent, cheap)."""
        want = self.should_run()
        if want and not self.timer.isActive():
            self._last = self._now()                             # nothing that happened while stopped counts
            self.timer.start()
        elif not want and self.timer.isActive():
            self.timer.stop()
            self._last = None

    def _on_timeout(self) -> None:
        t = self._now()
        dt = 0.0 if self._last is None else max(0.0, t - self._last)
        self._last = t
        self.step(dt)

    def step(self, dt: float) -> bool:
        """One animation step of `dt` real seconds (what a timer tick does). Returns True if the picture changed."""
        self.ticks += 1
        changed = self.preview.tick(self.session.display_scene, dt)
        if changed:
            self.on_frame()
        if not self.should_run():                                # e.g. paused from a callback
            self.sync()
        return changed

    def shutdown(self) -> None:
        """Stop for good: the timer never runs again (window closing)."""
        self._closed = True
        self.timer.stop()
        self._last = None
