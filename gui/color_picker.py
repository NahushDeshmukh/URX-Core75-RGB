"""ColorPicker panel: HEX / RGB input and 'Apply to selected keys'. Parsing and validation live in src.app.color_input; the edit itself
is EditorSession.apply_color (one undo step for any number of keys). Invalid input is rejected and nothing is applied."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QColorDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
                               QWidget)

from src.app import ColorInputError, EditorError, EditorSession, format_hex, parse_color_text, parse_rgb


class ColorPicker(QWidget):
    message = Signal(str)                      # status text for the main window

    def __init__(self, session: EditorSession, parent=None):
        super().__init__(parent)
        self.session = session
        self._rgb = (255, 255, 255)
        self._busy = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QLabel("COLOUR")
        head.setObjectName("heading")
        lay.addWidget(head)
        row = QHBoxLayout()
        self.swatch = QFrame()
        self.swatch.setFixedSize(44, 44)
        row.addWidget(self.swatch)
        col = QVBoxLayout()
        self.hex = QLineEdit()
        self.hex.setPlaceholderText("#RRGGBB  or  R, G, B")
        self.hex.setMaxLength(32)
        col.addWidget(self.hex)
        self.error = QLabel("")
        self.error.setObjectName("error")
        col.addWidget(self.error)
        row.addLayout(col, 1)
        lay.addLayout(row)
        grid = QGridLayout()
        self.spins = []
        for i, name in enumerate("RGB"):
            lab = QLabel(name)
            lab.setObjectName("muted")
            sp = QSpinBox()
            sp.setRange(0, 255)
            grid.addWidget(lab, 0, i)
            grid.addWidget(sp, 1, i)
            self.spins.append(sp)
            sp.valueChanged.connect(self._on_spin)
        lay.addLayout(grid)
        btns = QHBoxLayout()
        self.pick = QPushButton("Pick…")
        self.apply_btn = QPushButton("Apply to selected")
        self.apply_btn.setObjectName("primary")
        btns.addWidget(self.pick)
        btns.addWidget(self.apply_btn, 1)
        lay.addLayout(btns)
        self.hex.textEdited.connect(self._on_text)
        self.hex.returnPressed.connect(self.apply)
        self.apply_btn.clicked.connect(self.apply)
        self.pick.clicked.connect(self._open_dialog)
        self.set_color(self._rgb)
        self.refresh()

    # --- state ------------------------------------------------------------------------------------------------
    def current_color(self) -> tuple:
        return self._rgb

    def set_color(self, rgb) -> None:
        rgb = parse_rgb(*rgb)
        self._busy = True
        self._rgb = rgb
        self.hex.setText(format_hex(rgb))
        for sp, v in zip(self.spins, rgb):
            sp.setValue(v)
        self._busy = False
        self._set_invalid(None)
        self.swatch.setStyleSheet(f"background: {format_hex(rgb)}; border: 1px solid #3a3f49; border-radius: 6px;")
        self.refresh()

    def _set_invalid(self, msg: str | None) -> None:
        self.error.setText(msg or "")
        self.hex.setProperty("invalid", bool(msg))
        self.hex.style().unpolish(self.hex)
        self.hex.style().polish(self.hex)
        self.refresh()

    def refresh(self) -> None:
        ok = not self.error.text() and bool(self.session.selected_mapped)
        self.apply_btn.setEnabled(ok)

    # --- input ------------------------------------------------------------------------------------------------
    def _on_text(self, text: str) -> None:
        try:
            rgb = parse_color_text(text)
        except ColorInputError:
            self._set_invalid("Enter #RRGGBB or R, G, B (0-255)")
            return
        self._busy = True
        self._rgb = rgb
        for sp, v in zip(self.spins, rgb):
            sp.setValue(v)
        self._busy = False
        self.swatch.setStyleSheet(f"background: {format_hex(rgb)}; border: 1px solid #3a3f49; border-radius: 6px;")
        self._set_invalid(None)

    def _on_spin(self) -> None:
        if self._busy:
            return
        rgb = parse_rgb(*(sp.value() for sp in self.spins))
        self._busy = True
        self._rgb = rgb
        self.hex.setText(format_hex(rgb))
        self._busy = False
        self.swatch.setStyleSheet(f"background: {format_hex(rgb)}; border: 1px solid #3a3f49; border-radius: 6px;")
        self._set_invalid(None)

    def _open_dialog(self) -> None:
        c = QColorDialog.getColor(QColor(*self._rgb), self, "Pick a colour")
        if c.isValid():
            self.set_color((c.red(), c.green(), c.blue()))

    def apply(self) -> bool:
        """Apply the current colour to every selected mapped key (one undo step). Returns True if the scene changed."""
        if self.error.text():
            return False
        try:
            res = self.session.apply_color(self._rgb)
        except EditorError as e:
            self.message.emit(str(e))
            return False
        extra = f" ({len(res.skipped_unmapped)} unmapped key(s) skipped)" if res.skipped_unmapped else ""
        self.message.emit(f"Applied {format_hex(self._rgb)} to {len(res.applied)} key(s){extra}")
        return True
