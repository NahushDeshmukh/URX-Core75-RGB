"""LayerPanel: the base layer plus the scene's effect layers (top of the stack first). Structural only: selection, enable/disable,
ordering, blend mode and opacity. All edits go through EditorSession (one undo step each); no effects are defined here: the "Add effect"
menu lists whatever the registry offers. Opacity is disabled for the Base layer and whenever the blend mode is Replace (Replace ignores
the opacity slider in the engine; per-LED coverage still applies). Dragging the opacity slider shows a transient preview and commits ONE
undo step on release (Escape cancels). The panel is rebuilt only when the scene structure changes, never per animation frame."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout, QWidget)

from src.app import BASE_LAYER, EditorError, EditorSession
from src.engine import BlendMode

from .effect_panel import display_name, ordered_effect_types
from .widgets import DragSlider

_ID_ROLE = Qt.UserRole


class LayerPanel(QWidget):
    def __init__(self, session: EditorSession, parent=None):
        super().__init__(parent)
        self.session = session
        self._updating = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QLabel("LAYERS")
        head.setObjectName("heading")
        lay.addWidget(head)
        self.list = QListWidget()
        self.list.setMinimumHeight(130)
        lay.addWidget(self.list)
        row = QHBoxLayout()
        self.up, self.down = QPushButton("Up"), QPushButton("Down")
        self.add, self.remove = QPushButton("Add effect"), QPushButton("Remove")
        self.duplicate = QPushButton("Copy")
        self.duplicate.setToolTip("Duplicate the selected layer")
        self.add_menu = QMenu(self.add)
        for effect_type in ordered_effect_types():
            self.add_menu.addAction(display_name(effect_type), lambda t=effect_type: self._add(t))
        self.add.setMenu(self.add_menu)
        for b in (self.up, self.down, self.add, self.duplicate, self.remove):
            row.addWidget(b)
        lay.addLayout(row)
        brow = QHBoxLayout()
        brow.addWidget(QLabel("Blend"))
        self.blend = QComboBox()
        for m in BlendMode:
            self.blend.addItem(m.value.capitalize(), m.value)          # plain string data: Qt does not keep enum objects
        brow.addWidget(self.blend, 1)
        lay.addLayout(brow)
        orow = QHBoxLayout()
        orow.addWidget(QLabel("Opacity"))
        self.opacity = DragSlider()
        self.opacity.setRange(0, 100)                   # a drag previews transiently; release commits ONE undo step
        self.opacity_value = QLabel("100%")
        orow.addWidget(self.opacity, 1)
        orow.addWidget(self.opacity_value)
        lay.addLayout(orow)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.list.currentItemChanged.connect(self._on_select)
        self.list.itemChanged.connect(self._on_item_changed)
        self.up.clicked.connect(lambda: self._move(+1))
        self.down.clicked.connect(lambda: self._move(-1))
        self.duplicate.clicked.connect(self._duplicate)
        self.remove.clicked.connect(self._remove)
        self.blend.activated.connect(self._on_blend)
        self.opacity.committed.connect(self._on_opacity)
        self.opacity.previewed.connect(self._on_opacity_preview)
        self.opacity.cancelled.connect(self._on_opacity_cancel)
        self.refresh()

    # --- display ---------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        self._updating = True
        s = self.session
        self.list.clear()
        for layer in reversed(s.scene.layers):                      # top of the stack first
            item = QListWidgetItem(f"{layer.name}  ·  {layer.blend_mode.value}")
            item.setData(_ID_ROLE, layer.layer_id)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if layer.enabled else Qt.Unchecked)
            self.list.addItem(item)
        base = QListWidgetItem("Base layer  ·  per-key colours")
        base.setData(_ID_ROLE, BASE_LAYER)
        base.setFlags((base.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsUserCheckable)    # always on: cannot be disabled
        self.list.addItem(base)
        for i in range(self.list.count()):
            if self.list.item(i).data(_ID_ROLE) == s.selected_layer:
                self.list.setCurrentRow(i)
        self._refresh_controls()
        self._updating = False

    def _refresh_controls(self) -> None:
        s = self.session
        is_base = s.selected_layer == BASE_LAYER
        ids = [l.layer_id for l in s.scene.layers]
        self.up.setEnabled(not is_base and ids.index(s.selected_layer) < len(ids) - 1)
        self.down.setEnabled(not is_base and ids.index(s.selected_layer) > 0)
        self.remove.setEnabled(not is_base)
        self.duplicate.setEnabled(not is_base)
        self.blend.setEnabled(not is_base)
        if is_base:
            self.opacity.setEnabled(False)
            self.opacity.set_silently(100)
            self.opacity_value.setText("100%")
            self.blend.setCurrentIndex(self.blend.findData(BlendMode.REPLACE.value))
            self.note.setText("The base layer always exists and is always the bottom of the stack.")
            return
        layer = s.scene.get_layer(s.selected_layer)
        self.blend.setCurrentIndex(self.blend.findData(layer.blend_mode.value))
        self.opacity.set_silently(round(layer.opacity * 100))
        self.opacity_value.setText(f"{round(layer.opacity * 100)}%")
        replace = layer.blend_mode is BlendMode.REPLACE
        self.opacity.setEnabled(not replace)
        mask = "all keys" if layer.mask is None else f"{len(layer.mask)} LED(s)"
        self.note.setText(("Replace ignores opacity (per-LED coverage still applies). " if replace else "") +
                          f"{display_name(layer.effect_type)} · {mask}")

    # --- actions ---------------------------------------------------------------------------------------------
    def _run(self, fn) -> None:
        try:
            fn()
        except EditorError as e:
            self.note.setText(str(e))

    def _on_select(self, cur, _prev) -> None:
        if self._updating or cur is None:
            return
        self._run(lambda: self.session.select_layer(cur.data(_ID_ROLE)))

    def _on_item_changed(self, item) -> None:
        if self._updating or item.data(_ID_ROLE) == BASE_LAYER:
            return
        self._run(lambda: self.session.set_layer_enabled(item.data(_ID_ROLE), item.checkState() == Qt.Checked))

    def _move(self, delta: int) -> None:
        self._run(lambda: self.session.move_layer(self.session.selected_layer, delta))

    def _add(self, effect_type: str = "static") -> None:
        self._run(lambda: self.session.add_effect_layer(effect_type))

    def _duplicate(self) -> None:
        self._run(lambda: self.session.duplicate_layer(self.session.selected_layer))

    def _remove(self) -> None:
        self._run(lambda: self.session.remove_layer(self.session.selected_layer))

    def _on_blend(self, _index: int) -> None:
        if self._updating or self.session.selected_layer == BASE_LAYER:
            return
        self._run(lambda: self.session.set_layer_blend_mode(self.session.selected_layer, self.blend.currentData()))

    def _on_opacity(self, value: int) -> None:
        if self._updating or self.session.selected_layer == BASE_LAYER:
            return
        self.opacity_value.setText(f"{value}%")
        self._run(lambda: self.session.set_layer_opacity(self.session.selected_layer, value / 100))

    def _on_opacity_preview(self, value: int) -> None:
        if self._updating or self.session.selected_layer == BASE_LAYER:
            return
        self.opacity_value.setText(f"{value}%")
        self._run(lambda: self.session.preview_layer_change(self.session.selected_layer, opacity=value / 100))

    def _on_opacity_cancel(self) -> None:
        self.session.cancel_preview()
        self._refresh_controls()
