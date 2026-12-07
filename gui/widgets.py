"""Small reusable controls. They only report what the user did (previewed / committed / cancelled); the session decides what that means.

DragSlider: a slider that distinguishes a DRAG from a discrete change.
  * while the handle is held down every movement emits `previewed(value)`  (the window shows a transient candidate; no undo entry);
  * releasing emits `committed(final value)` once                           (one undo entry);
  * Escape during a drag restores the start value and emits `cancelled()`   (nothing was applied);
  * any change not made by dragging (click on the groove, keyboard, setValue) emits `committed(value)` immediately.
Code that updates the slider from state must block its signals (`set_silently`).

ValueRow: label + DragSlider + exact numeric entry for one number (float or int), with a soft slider range so rare large values stay
editable by typing.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDoubleSpinBox, QHBoxLayout, QLabel, QSlider, QWidget


class DragSlider(QSlider):
    previewed = Signal(int)
    committed = Signal(int)
    cancelled = Signal()

    def __init__(self, orientation=Qt.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self._origin = 0
        self._cancel = False
        self.sliderPressed.connect(self._on_pressed)
        self.sliderReleased.connect(self._on_released)
        self.valueChanged.connect(self._on_changed)

    def _on_pressed(self) -> None:
        self._origin, self._cancel = self.value(), False

    def _on_changed(self, value: int) -> None:
        (self.previewed if self.isSliderDown() else self.committed).emit(value)

    def _on_released(self) -> None:
        if self._cancel:
            self._cancel = False
            self.cancelled.emit()
        else:
            self.committed.emit(self.value())

    def cancel_drag(self) -> bool:
        """Abort a drag in progress: back to the start value, nothing committed. False if no drag is running."""
        if not self.isSliderDown():
            return False
        self._cancel = True
        self.set_silently(self._origin)
        self.setSliderDown(False)
        return True

    def set_silently(self, value: int) -> None:
        was = self.blockSignals(True)
        self.setValue(value)
        self.blockSignals(was)

    def keyPressEvent(self, ev) -> None:
        if ev.key() == Qt.Key_Escape and self.cancel_drag():
            ev.accept()
            return
        super().keyPressEvent(ev)


class ValueRow(QWidget):
    previewed = Signal(float)
    committed = Signal(float)
    cancelled = Signal()

    def __init__(self, label: str, minimum: float, maximum: float, step: float, decimals: int = 2, slider_max: float | None = None,
                 integer: bool = False, tooltip: str = "", parent=None):
        super().__init__(parent)
        self.minimum, self.maximum, self.step, self.integer = float(minimum), float(maximum), float(step), integer
        self._slider_max = float(slider_max if slider_max is not None else maximum)
        self._steps = max(1, round((self._slider_max - self.minimum) / self.step))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(label)
        self.label.setMinimumWidth(78)
        self.slider = DragSlider()
        self.slider.setRange(0, self._steps)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(self.minimum, self.maximum)
        self.spin.setDecimals(0 if integer else decimals)
        self.spin.setSingleStep(self.step)
        self.spin.setKeyboardTracking(False)
        self.spin.setMinimumWidth(66)
        for w in (self.label, self.slider, self.spin):
            lay.addWidget(w, 1 if w is self.slider else 0)
        if tooltip:
            for w in (self.label, self.slider, self.spin):
                w.setToolTip(tooltip)
        self._start_value = self.minimum
        self.slider.sliderPressed.connect(lambda: setattr(self, "_start_value", self.spin.value()))
        self.slider.previewed.connect(lambda i: self._from_slider(i, self.previewed))
        self.slider.committed.connect(lambda i: self._from_slider(i, self.committed))
        self.slider.cancelled.connect(self._on_cancelled)
        self.spin.valueChanged.connect(lambda v: self._from_spin(v))

    # --- value <-> slider position ---------------------------------------------------------------------------
    def _to_pos(self, v: float) -> int:
        return min(self._steps, max(0, round((v - self.minimum) / self.step)))

    def _value_at(self, pos: int) -> float:
        v = min(self.maximum, self.minimum + pos * self.step)
        return float(round(v)) if self.integer else round(v, 6)

    def _emit(self, sig, v: float) -> None:
        sig.emit(float(int(v)) if self.integer else v)

    def _from_slider(self, pos: int, sig) -> None:
        v = self._value_at(pos)
        self._sync_spin(v)
        self._emit(sig, v)

    def _on_cancelled(self) -> None:
        """A drag was aborted: show the exact value it started from again (also when it lay beyond the soft slider range)."""
        self.set_value(self._start_value)
        self.cancelled.emit()

    def _from_spin(self, v: float) -> None:
        self.slider.set_silently(self._to_pos(v))
        self._emit(self.committed, v)

    def _sync_spin(self, v: float) -> None:
        was = self.spin.blockSignals(True)
        self.spin.setValue(v)
        self.spin.blockSignals(was)

    def set_value(self, v: float) -> None:
        """Show `v` without emitting anything."""
        self.slider.set_silently(self._to_pos(v))
        self._sync_spin(v)

    def value(self) -> float:
        return self.spin.value()
