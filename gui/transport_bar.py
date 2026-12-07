"""TransportBar: Play / Pause, Reset, preview speed and the animation time. It calls the PreviewController (which owns the AnimationClock)
and tells the PreviewDriver to re-evaluate its timer; it holds no clock and no timer itself.

Preview speed is a PREVIEW control (how fast the preview runs); each layer's own saved `speed` is edited in the effect panel.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from src.app import PreviewController

from .preview_driver import PreviewDriver

SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0)


def format_time(seconds: float) -> str:
    m, s = divmod(max(0.0, seconds), 60)
    return f"{int(m)}:{s:05.2f}"


class TransportBar(QWidget):
    def __init__(self, preview: PreviewController, driver: PreviewDriver, on_reset, parent=None):
        super().__init__(parent)
        self.preview, self.driver, self._on_reset = preview, driver, on_reset
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.play = QPushButton("Pause")
        self.play.setMinimumWidth(78)
        self.reset = QPushButton("Reset")
        lab = QLabel("Preview speed")
        lab.setObjectName("muted")
        self.speed = QComboBox()
        for v in SPEEDS:
            self.speed.addItem(f"{v:g}×", v)
        self.time = QLabel("0:00.00")
        self.time.setMinimumWidth(56)
        self.cycle = QProgressBar()
        self.cycle.setRange(0, 1000)
        self.cycle.setTextVisible(False)
        self.cycle.setFixedHeight(6)
        self.cycle.setToolTip("Position within one base period (4 s at speed 1)")
        self.status = QLabel("")
        self.status.setObjectName("muted")
        for w in (self.play, self.reset, lab, self.speed):
            row.addWidget(w)
        row.addSpacing(10)
        row.addWidget(self.time)
        row.addWidget(self.cycle, 1)
        row.addWidget(self.status)
        self.play.clicked.connect(self._toggle)
        self.reset.clicked.connect(self._reset)
        self.speed.activated.connect(lambda _i: self._set_speed())
        self.refresh()

    def _toggle(self) -> None:
        self.preview.toggle()
        self.driver.sync()
        self.refresh()

    def _reset(self) -> None:
        self.preview.reset()
        self._on_reset()                                 # repaint the keyboard at phase 0 right away
        self.driver.sync()
        self.refresh()

    def _set_speed(self) -> None:
        self.preview.time_scale = self.speed.currentData()

    def update_time(self) -> None:
        """Cheap: called on every animation frame (two label/bar updates, no layout work)."""
        t = self.preview.time
        text = format_time(t)
        if self.time.text() != text:
            self.time.setText(text)
        self.cycle.setValue(int((t / self.preview.settings.base_period_s % 1.0) * 1000))

    def refresh(self) -> None:
        playing = self.preview.playing
        self.play.setText("Pause" if playing else "Play")
        if self.speed.currentData() != self.preview.time_scale:
            i = self.speed.findData(self.preview.time_scale)
            if i >= 0:
                self.speed.setCurrentIndex(i)
        if not playing:
            self.status.setText("Paused")
        elif self.driver.running:
            self.status.setText("Playing")
        elif self.preview.mode != "composite":
            self.status.setText("Base-only view: no animation shown")
        else:
            self.status.setText("Idle: no animated layer")
        self.update_time()
