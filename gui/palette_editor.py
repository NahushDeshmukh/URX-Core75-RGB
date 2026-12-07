"""PaletteEditor: add, remove, edit, reorder and preview an effect's colours.

It only DISPLAYS a palette and reports what the user asked for: `changed(tuple)` carries the complete new palette (the panel hands it to
EditorSession.set_layer_palette, one undo step) and `failed(str)` a refusal message. The rules (minimum size from the effect registry,
maximum size, valid colours) live in src/app/palette_ops.py. Nothing is dropped silently: a refused edit leaves the palette as it was.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from src.app import (ColorInputError, PRESETS, PaletteError, add_color, can_add, can_remove, format_hex, move_color, parse_hex, preset,
                     remove_color, sample_strip, set_color)

from .dialogs import Dialogs


class PaletteBar(QWidget):
    """The palette as a smooth strip (first colour to last), the way a gradient effect lays it out."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.palette_colors: tuple = ()
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_palette(self, colours) -> None:
        self.palette_colors = tuple(colours)
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if not self.palette_colors:
            p.setPen(QColor("#3a3f49"))
            p.drawRoundedRect(r, 4, 4)
            p.setPen(QColor("#8a919d"))
            p.drawText(self.rect(), Qt.AlignCenter, "empty (uses the hue wheel)")
            return
        n = max(2, int(r.width() // 3))
        colours = sample_strip(self.palette_colors, n)
        w = r.width() / n
        p.setPen(Qt.NoPen)
        for i, c in enumerate(colours):
            p.setBrush(QColor(*c))
            p.drawRect(QRectF(r.left() + i * w, r.top(), w + 1, r.height()))
        p.setBrush(Qt.NoBrush)
        p.setPen(QColor("#3a3f49"))
        p.drawRoundedRect(r, 4, 4)


def _swatch(rgb) -> QIcon:
    pm = QPixmap(18, 18)
    pm.fill(QColor(*rgb))
    return QIcon(pm)


class PaletteEditor(QWidget):
    changed = Signal(object)         # tuple of (r, g, b): the complete requested palette
    failed = Signal(str)

    def __init__(self, dialogs: Dialogs | None = None, parent=None):
        super().__init__(parent)
        self.dialogs = dialogs or Dialogs(self)
        self._palette: tuple = ()
        self._minimum = 0
        self._pending_row: int | None = None          # row to select once the requested palette arrives (new / moved colour)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        head = QLabel("PALETTE")
        head.setObjectName("heading")
        lay.addWidget(head)
        self.bar = PaletteBar()
        lay.addWidget(self.bar)
        self.list = QListWidget()
        self.list.setIconSize(QSize(18, 18))
        self.list.setFixedHeight(104)
        lay.addWidget(self.list)
        row = QHBoxLayout()
        self.add_btn, self.remove_btn = QPushButton("Add"), QPushButton("Remove")
        self.up_btn, self.down_btn, self.edit_btn = QPushButton("Up"), QPushButton("Down"), QPushButton("Edit…")
        for b in (self.add_btn, self.remove_btn, self.up_btn, self.down_btn, self.edit_btn):
            row.addWidget(b)
        lay.addLayout(row)
        hrow = QHBoxLayout()
        self.hex = QLineEdit()
        self.hex.setPlaceholderText("#RRGGBB")
        self.hex.setMaxLength(16)
        self.set_btn = QPushButton("Set")
        self.set_btn.setToolTip("Replace the selected colour with this HEX value (Enter)")
        self.add_hex_btn = QPushButton("Add HEX")
        for w in (self.hex, self.set_btn, self.add_hex_btn):
            hrow.addWidget(w, 1 if w is self.hex else 0)
        lay.addLayout(hrow)
        self.presets = QComboBox()
        self.presets.addItem("Presets…", None)
        for name in PRESETS:
            self.presets.addItem(name, name)
        lay.addWidget(self.presets)
        self.error = QLabel("")
        self.error.setObjectName("error")
        self.error.setWordWrap(True)
        lay.addWidget(self.error)

        self.list.currentRowChanged.connect(lambda _r: self._update_buttons())
        self.list.itemDoubleClicked.connect(lambda _i: self._edit())
        self.add_btn.clicked.connect(self._add)
        self.remove_btn.clicked.connect(self._remove)
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(+1))
        self.edit_btn.clicked.connect(self._edit)
        self.set_btn.clicked.connect(self._set_hex)
        self.hex.returnPressed.connect(self._set_hex)
        self.add_hex_btn.clicked.connect(self._add_hex)
        self.presets.activated.connect(self._preset)

    # --- display -----------------------------------------------------------------------------------------------
    def set_palette(self, colours, minimum: int = 0) -> None:
        """Show `colours` (no signals emitted). `minimum` = fewest colours the effect accepts (from the registry)."""
        keep = self._pending_row if self._pending_row is not None else self.list.currentRow()
        self._pending_row = None
        self._palette, self._minimum = tuple(colours), minimum
        self.list.blockSignals(True)
        self.list.clear()
        for i, c in enumerate(self._palette):
            self.list.addItem(QListWidgetItem(_swatch(c), f"{i + 1}.  {format_hex(c)}"))
        if self._palette:
            self.list.setCurrentRow(min(max(keep, 0), len(self._palette) - 1))
        self.list.blockSignals(False)
        self.bar.set_palette(self._palette)
        self._update_buttons()

    @property
    def palette(self) -> tuple:
        return self._palette

    def _update_buttons(self) -> None:
        i, n = self.list.currentRow(), len(self._palette)
        has = i >= 0
        self.add_btn.setEnabled(can_add(self._palette))
        self.add_hex_btn.setEnabled(can_add(self._palette))
        self.remove_btn.setEnabled(has and can_remove(self._palette, self._minimum))
        self.up_btn.setEnabled(has and i > 0)
        self.down_btn.setEnabled(has and i < n - 1)
        self.edit_btn.setEnabled(has)
        self.set_btn.setEnabled(has)
        self.remove_btn.setToolTip("" if can_remove(self._palette, self._minimum)
                                   else f"This effect needs at least {self._minimum} colour{'s' if self._minimum != 1 else ''}")

    # --- actions: every one asks for a complete new palette, or explains the refusal --------------------------------
    def _request(self, fn, select: int | None = None) -> None:
        self.error.setText("")
        try:
            new = fn()
        except (PaletteError, ColorInputError) as e:
            self.error.setText(str(e))
            self.failed.emit(str(e))
            return
        if new == self._palette:
            return
        self._pending_row = select
        self.changed.emit(new)
        self._pending_row = None                       # (the panel normally calls set_palette during emit; this covers a refusal)

    def _add(self) -> None:
        start = self._palette[self.list.currentRow()] if self.list.currentRow() >= 0 else (255, 255, 255)
        colour = self.dialogs.pick_color(start)
        if colour is not None:
            self._request(lambda: add_color(self._palette, colour), select=len(self._palette))

    def _add_hex(self) -> None:
        self._request(lambda: add_color(self._palette, parse_hex(self.hex.text())), select=len(self._palette))

    def _set_hex(self) -> None:
        i = self.list.currentRow()
        if i < 0:
            self._add_hex()
            return
        self._request(lambda: set_color(self._palette, i, parse_hex(self.hex.text())))

    def _edit(self) -> None:
        i = self.list.currentRow()
        if i < 0:
            return
        colour = self.dialogs.pick_color(self._palette[i])
        if colour is not None:
            self._request(lambda: set_color(self._palette, i, colour))

    def _remove(self) -> None:
        i = self.list.currentRow()
        if i >= 0:
            self._request(lambda: remove_color(self._palette, i, self._minimum), select=max(0, i - 1))

    def _move(self, delta: int) -> None:
        i = self.list.currentRow()
        if i >= 0:
            self._request(lambda: move_color(self._palette, i, delta), select=i + delta)

    def _preset(self, _index: int) -> None:
        name = self.presets.currentData()
        self.presets.setCurrentIndex(0)
        if name is not None:
            self._request(lambda: preset(name))
