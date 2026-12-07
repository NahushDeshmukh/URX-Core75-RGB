"""EffectPanel: properties of the selected effect layer, GENERATED from the registry metadata (EffectInfo / ParamSpec).

Nothing here knows any particular effect: which controls appear (palette, speed, direction) comes from `EffectInfo.uses_*`, and the
effect-specific settings come from `EffectInfo.params` (one control per ParamSpec kind: float/int slider+entry, bool checkbox, choice
combo, colour swatch+HEX). A new effect registered in the engine catalog therefore shows up with a working panel and no GUI change.

Every edit goes through EditorSession: dragging a slider shows a TRANSIENT candidate (no undo entry), releasing commits ONE undo step,
Escape cancels. Invalid input shows the validation message, restores the controls to the last valid configuration and leaves the scene
unchanged. The panel is rebuilt only when the selected layer or its effect type changes, never per animation frame.
"""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)

from src.app import BASE_LAYER, ColorInputError, EditorError, EditorSession, format_hex, parse_hex
from src.engine import effect_names
from src.models import effect_info_for, supported_effect_types

from . import theme
from .dialogs import Dialogs
from .palette_editor import PaletteEditor
from .widgets import ValueRow

DIRECTIONS = (("Forward", "forward"), ("Reverse", "reverse"))


def ordered_effect_types() -> list:
    """Registered effect types, built-ins in catalog order first, then any other registered type."""
    known = list(effect_names())
    return [n for n in known if n in supported_effect_types()] + [n for n in supported_effect_types() if n not in known]


def display_name(effect_type: str) -> str:
    info = effect_info_for(effect_type)
    return info.display_name if info is not None else effect_type


class _Handlers:
    """What a generated control may call: preview (drag), commit (final value), cancel (drag aborted), error (message)."""
    def __init__(self, preview, commit, cancel, error):
        self.preview, self.commit, self.cancel, self.error = preview, commit, cancel, error


class ParamControl:
    """One generated control for one ParamSpec. `widget` is the Qt widget, `set_value` shows a value without emitting anything."""

    def __init__(self, spec, handlers: _Handlers, dialogs: Dialogs):
        self.spec, self.kind = spec, spec.kind
        h = handlers
        tip = spec.help or ""
        if spec.kind in ("float", "int"):
            lo = 0.0 if spec.minimum is None else spec.minimum
            hi = 100.0 if spec.maximum is None else spec.maximum
            step = spec.step or (1 if spec.kind == "int" else max((hi - lo) / 100, 0.001))
            self.widget = ValueRow(spec.label, lo, hi, step, decimals=2, integer=spec.kind == "int", tooltip=tip)
            self.widget.previewed.connect(lambda v: h.preview(self._cast(v)))
            self.widget.committed.connect(lambda v: h.commit(self._cast(v)))
            self.widget.cancelled.connect(h.cancel)
            self.set_value = self.widget.set_value
        elif spec.kind == "bool":
            self.widget = QCheckBox(spec.label)
            self.widget.setToolTip(tip)
            self.widget.clicked.connect(lambda checked: h.commit(bool(checked)))
            self.set_value = lambda v: self._silently(lambda: self.widget.setChecked(bool(v)))
        elif spec.kind == "choice":
            self.widget = QWidget()
            row = QHBoxLayout(self.widget)
            row.setContentsMargins(0, 0, 0, 0)
            lab = QLabel(spec.label)
            lab.setMinimumWidth(78)
            self.combo = QComboBox()
            for c in spec.choices:
                self.combo.addItem(str(c).replace("_", " ").capitalize(), c)        # "ease_out" -> "Ease out" (the value stays the key)
            row.addWidget(lab)
            row.addWidget(self.combo, 1)
            self.widget.setToolTip(tip)
            self.combo.activated.connect(lambda _i: h.commit(self.combo.currentData()))
            self.set_value = lambda v: self.combo.setCurrentIndex(max(0, self.combo.findData(v)))
        else:                                                                            # colour
            self.widget = QWidget()
            row = QHBoxLayout(self.widget)
            row.setContentsMargins(0, 0, 0, 0)
            lab = QLabel(spec.label)
            lab.setMinimumWidth(78)
            self.swatch = QPushButton()
            self.swatch.setFixedSize(30, 22)
            self.swatch.setToolTip("Pick a colour")
            self.hex = QLineEdit()
            self.hex.setMaxLength(16)
            row.addWidget(lab)
            row.addWidget(self.swatch)
            row.addWidget(self.hex, 1)
            self.widget.setToolTip(tip)

            def from_hex():
                try:
                    h.commit(format_hex(parse_hex(self.hex.text())))
                except ColorInputError as e:
                    h.error(str(e))

            def from_dialog():
                c = dialogs.pick_color(parse_hex(self.hex.text()) if self._valid_hex() else (255, 255, 255))
                if c is not None:
                    h.commit(format_hex(c))

            self.hex.returnPressed.connect(from_hex)
            self.hex.editingFinished.connect(lambda: from_hex() if self.hex.isModified() else None)
            self.swatch.clicked.connect(from_dialog)
            self.set_value = self._set_colour

    def _cast(self, v):
        return int(v) if self.kind == "int" else float(v)

    def _valid_hex(self) -> bool:
        try:
            parse_hex(self.hex.text())
            return True
        except ColorInputError:
            return False

    def _silently(self, fn) -> None:
        was = self.widget.blockSignals(True)
        fn()
        self.widget.blockSignals(was)

    def _set_colour(self, value) -> None:
        self.hex.setText(str(value))
        self.hex.setModified(False)
        self.swatch.setStyleSheet(f"background: {value}; border: 1px solid {theme.BORDER};")


class EffectPanel(QWidget):
    def __init__(self, session: EditorSession, dialogs: Dialogs | None = None, parent=None):
        super().__init__(parent)
        self.session = session
        self.dialogs = dialogs or Dialogs(self)
        self._key = None
        self._updating = False
        self._controls: dict = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QLabel("EFFECT")
        head.setObjectName("heading")
        lay.addWidget(head)
        self.placeholder = QLabel("Select an effect layer to edit its settings. The base layer holds the per-key colours.")
        self.placeholder.setObjectName("muted")
        self.placeholder.setWordWrap(True)
        lay.addWidget(self.placeholder)

        self.content = QWidget()
        c = QVBoxLayout(self.content)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(8)
        self.name = QLineEdit()
        self.name.setToolTip("Layer name (Enter to rename; undoable)")
        c.addWidget(self.name)
        trow = QHBoxLayout()
        self.type_combo = QComboBox()
        for t in ordered_effect_types():
            self.type_combo.addItem(display_name(t), t)
        self.enabled = QCheckBox("Enabled")
        trow.addWidget(self.type_combo, 1)
        trow.addWidget(self.enabled)
        c.addLayout(trow)
        self.speed = ValueRow("Speed", 0, 100, 0.05, decimals=2, slider_max=10, tooltip="Multiples of the base period (0 = frozen)")
        c.addWidget(self.speed)
        self.direction_row = QWidget()
        d = QHBoxLayout(self.direction_row)
        d.setContentsMargins(0, 0, 0, 0)
        dl = QLabel("Direction")
        dl.setMinimumWidth(78)
        self.direction = QComboBox()
        for text, value in DIRECTIONS:
            self.direction.addItem(text, value)
        d.addWidget(dl)
        d.addWidget(self.direction, 1)
        c.addWidget(self.direction_row)
        self.palette = PaletteEditor(self.dialogs)
        c.addWidget(self.palette)
        self.params_box = QVBoxLayout()
        self.params_box.setSpacing(6)
        c.addLayout(self.params_box)
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f"color: {theme.BORDER};")
        c.addWidget(sep)
        mhead = QLabel("KEY MASK")
        mhead.setObjectName("heading")
        c.addWidget(mhead)
        self.mask_text = QLabel("")
        self.mask_text.setObjectName("muted")
        self.mask_text.setWordWrap(True)
        c.addWidget(self.mask_text)
        mrow = QHBoxLayout()
        self.mask_set = QPushButton("Use selected keys")
        self.mask_clear = QPushButton("All keys")
        mrow.addWidget(self.mask_set)
        mrow.addWidget(self.mask_clear)
        c.addLayout(mrow)
        self.error = QLabel("")
        self.error.setObjectName("error")
        self.error.setWordWrap(True)
        c.addWidget(self.error)
        lay.addWidget(self.content)

        self.name.editingFinished.connect(self._rename)
        self.type_combo.activated.connect(lambda _i: self._run(lambda: self.session.set_layer_effect_type(self._id(), self.type_combo.currentData())))
        self.enabled.clicked.connect(lambda on: self._run(lambda: self.session.set_layer_enabled(self._id(), bool(on))))
        self.speed.previewed.connect(lambda v: self._preview(speed=v))
        self.speed.committed.connect(lambda v: self._run(lambda: self.session.set_layer_speed(self._id(), v)))
        self.speed.cancelled.connect(self.session.cancel_preview)
        self.direction.activated.connect(lambda _i: self._run(lambda: self.session.set_layer_direction(self._id(), self.direction.currentData())))
        self.palette.changed.connect(lambda pal: self._run(lambda: self.session.set_layer_palette(self._id(), pal)))
        self.palette.failed.connect(lambda _m: self.sync_palette())
        self.mask_set.clicked.connect(lambda: self._run(lambda: self.session.set_layer_mask_from_selection(self._id())))
        self.mask_clear.clicked.connect(lambda: self._run(lambda: self.session.clear_layer_mask(self._id())))
        self.refresh()

    # --- helpers -----------------------------------------------------------------------------------------------
    def _id(self) -> str:
        return self.session.selected_layer

    def _has_layer(self) -> bool:
        s = self.session
        return s.selected_layer != BASE_LAYER and s.selected_layer in [l.layer_id for l in s.scene.layers]

    def _run(self, fn) -> None:
        """Run one edit. On a refused edit: show why, drop any drag candidate and put the controls back to the valid configuration."""
        if self._updating:
            return
        self.error.setText("")
        try:
            fn()
        except EditorError as e:
            self.error.setText(str(e))
            self.session.cancel_preview()
            self.refresh()

    def _preview(self, **changes) -> None:
        self._run(lambda: self.session.preview_layer_change(self._id(), **changes))

    def _rename(self) -> None:
        if self._has_layer() and self.name.text() != self.session.scene.get_layer(self._id()).name:
            self._run(lambda: self.session.rename_layer(self._id(), self.name.text()))

    def sync_palette(self) -> None:
        if self._has_layer():
            layer = self.session.scene.get_layer(self._id())
            self.palette.set_palette(layer.palette, layer.info.min_palette if layer.info is not None else 0)

    # --- generated settings ------------------------------------------------------------------------------------
    def _rebuild_params(self, layer) -> None:
        while self.params_box.count():
            item = self.params_box.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()                                    # gone from the screen NOW, not when Qt gets to the deferred delete
                w.setParent(None)
                w.deleteLater()
        self._controls = {}
        info = layer.info
        for spec in (info.params if info is not None else ()):
            key = spec.key
            handlers = _Handlers(
                preview=lambda v, key=key: self._run(lambda: self.session.preview_layer_param(self._id(), key, v)),
                commit=lambda v, key=key: self._run(lambda: self.session.set_layer_param(self._id(), key, v)),
                cancel=self.session.cancel_preview,
                error=lambda m: self.error.setText(m))
            control = ParamControl(spec, handlers, self.dialogs)
            self._controls[key] = control
            self.params_box.addWidget(control.widget)

    # --- display -----------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        if not self._has_layer():
            self.placeholder.show()
            self.content.hide()
            self._key = None
            return
        layer = self.session.scene.get_layer(self._id())
        info = layer.info
        self.placeholder.hide()
        self.content.show()
        self._updating = True
        try:
            key = (layer.layer_id, layer.effect_type)
            if key != self._key:
                self._rebuild_params(layer)
                self._key = key
            if not self.name.hasFocus():
                self.name.setText(layer.name)
            self.type_combo.setCurrentIndex(max(0, self.type_combo.findData(layer.effect_type)))
            self.enabled.setChecked(layer.enabled)
            self.speed.setVisible(info is not None and info.uses_speed)
            self.speed.set_value(layer.speed)
            self.direction_row.setVisible(info is not None and info.uses_direction)
            self.direction.setCurrentIndex(max(0, self.direction.findData(layer.direction)))
            self.palette.setVisible(info is not None and info.uses_palette)
            self.sync_palette()
            for k, control in self._controls.items():
                control.set_value(layer.config[k])
            keys = self.session.layer_mask_keys(layer.layer_id)
            if keys is None:
                self.mask_text.setText("All keys")
            else:
                shown = ", ".join(keys[:6]) + (" …" if len(keys) > 6 else "")
                extra = len(layer.mask) - len(keys)
                self.mask_text.setText(f"{len(keys)} key{'s' if len(keys) != 1 else ''}: {shown}" +
                                       (f" (+{extra} LED{'s' if extra != 1 else ''} without a mapped key)" if extra else ""))
            self.mask_set.setEnabled(bool(self.session.selected_mapped))
            self.mask_clear.setEnabled(layer.mask is not None)
        finally:
            self._updating = False
