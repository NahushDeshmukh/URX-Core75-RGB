"""Top toolbar: scene name, undo/redo, save, selection shortcuts and preview mode."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit, QSizePolicy, QToolBar, QWidget

from src.app import EditorError, EditorSession, MODES, PreviewController


class SceneToolbar(QToolBar):
    def __init__(self, session: EditorSession, preview: PreviewController, on_save, on_preview_changed, parent=None):
        super().__init__("Scene", parent)
        self.session, self.preview = session, preview
        self.setMovable(False)
        self.name = QLineEdit()
        self.name.setMinimumWidth(240)
        self.name.setToolTip("Scene name (press Enter to rename; undoable)")
        self.addWidget(self.name)
        self.addSeparator()
        self.act_undo = QAction("Undo", self)
        self.act_undo.setShortcut(QKeySequence.Undo)
        self.act_redo = QAction("Redo", self)
        self.act_redo.setShortcuts([QKeySequence.Redo, QKeySequence("Ctrl+Shift+Z")])
        self.act_save = QAction("Save", self)
        self.act_save.setShortcut(QKeySequence.Save)
        self.act_all = QAction("Select all mapped", self)
        self.act_all.setShortcut(QKeySequence("Ctrl+A"))
        self.act_clear = QAction("Clear selection", self)
        self.act_clear.setShortcut(QKeySequence(Qt.Key_Escape))
        for a in (self.act_undo, self.act_redo, self.act_save):
            self.addAction(a)
        self.addSeparator()
        for a in (self.act_all, self.act_clear):
            self.addAction(a)
        self.addSeparator()
        lab = QLabel("Preview")
        lab.setObjectName("muted")
        self.addWidget(lab)
        self.mode = QComboBox()
        self.mode.addItem("Composite", "composite")
        self.mode.addItem("Base only", "base")
        self.addWidget(self.mode)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.addWidget(spacer)
        self.state = QLabel("")
        self.state.setObjectName("muted")
        self.addWidget(self.state)

        self.act_undo.triggered.connect(session.undo)
        self.act_redo.triggered.connect(session.redo)
        self.act_save.triggered.connect(on_save)
        self.act_all.triggered.connect(session.select_all_mapped)
        self.act_clear.triggered.connect(session.clear_selection)
        self.name.editingFinished.connect(self._rename)
        self.mode.activated.connect(lambda _i: self._set_mode(on_preview_changed))
        self.refresh()

    def _rename(self) -> None:
        text = self.name.text()
        if text == self.session.scene.name:
            return
        try:
            self.session.rename(text)
        except EditorError:
            self.name.setText(self.session.scene.name)          # invalid name: keep the old one

    def _set_mode(self, notify) -> None:
        self.preview.mode = self.mode.currentData()
        notify()

    def refresh(self) -> None:
        s = self.session
        if not self.name.hasFocus():
            self.name.setText(s.scene.name)
        self.act_undo.setEnabled(s.can_undo)
        self.act_redo.setEnabled(s.can_redo)
        self.act_undo.setText("Undo" if not s.can_undo else f"Undo {s.undo_label}")
        self.act_redo.setText("Redo" if not s.can_redo else f"Redo {s.redo_label}")
        self.act_undo.setToolTip(self.act_undo.text())
        self.act_redo.setToolTip(self.act_redo.text())
        self.act_all.setEnabled(True)
        self.act_clear.setEnabled(bool(s.selection))
        self.state.setText("Unsaved changes" if s.is_dirty else "Saved")
        self.mode.setCurrentIndex(self.mode.findData(self.preview.mode))
