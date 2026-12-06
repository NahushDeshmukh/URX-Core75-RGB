"""MainWindow: wires the panels to one EditorSession. Left: scenes. Centre: keyboard + preview. Right: selection, colour, layers.

This window never opens a device and sends nothing: the preview is software only (engine -> colours on screen).
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QMainWindow, QScrollArea, QSplitter, QVBoxLayout, QWidget)

from src.app import EditorError, EditorSession, PreviewController

from . import theme
from .color_picker import ColorPicker
from .dialogs import Dialogs
from .key_info import KeyInfo
from .keyboard_widget import KeyboardWidget
from .layer_panel import LayerPanel
from .scene_panel import ScenePanel
from .scene_toolbar import SceneToolbar


class MainWindow(QMainWindow):
    def __init__(self, session: EditorSession, preview: PreviewController | None = None, dialogs: Dialogs | None = None):
        super().__init__()
        self.session = session
        self.preview = preview or PreviewController(session.profile)
        self.dialogs = dialogs or Dialogs(self)
        self.setStyleSheet(theme.STYLESHEET)
        self.resize(1480, 820)

        self.keyboard = KeyboardWidget(session, self.preview)
        self.scenes = ScenePanel(session, self.dialogs, self.confirm_discard)
        self.info = KeyInfo(session)
        self.picker = ColorPicker(session)
        self.layers = LayerPanel(session)
        self.toolbar = SceneToolbar(session, self.preview, self.save, self._refresh)
        self.addToolBar(self.toolbar)

        left = QWidget()
        left.setObjectName("sidebar")
        QVBoxLayout(left).addWidget(self.scenes)
        left.layout().setContentsMargins(0, 0, 0, 0)

        centre = QWidget()
        centre.setObjectName("root")
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(14, 14, 14, 8)
        cl.addWidget(self.keyboard, 1)
        legend = QLabel(f'<span style="color:{theme.OK}">●</span> physically confirmed &nbsp;&nbsp; '
                        f'<span style="color:{theme.WARN}">●</span> capture-supported &nbsp;&nbsp; '
                        f'<span style="color:{theme.MUTED}">▭</span> dashed = no RGB mapping (visible, not editable) '
                        f'&nbsp;&nbsp; Ctrl-click: multi-select')
        legend.setObjectName("muted")
        cl.addWidget(legend)

        right = QWidget()
        right.setObjectName("sidebar")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 14, 14, 14)
        rl.setSpacing(16)
        for w in (self.info, self.picker, self.layers):
            rl.addWidget(w)
        rl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(right)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setObjectName("sidebar")

        split = QSplitter(Qt.Horizontal)
        for w, width in ((left, 230), (centre, 900), (scroll, 320)):
            split.addWidget(w)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 900, 320])
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)

        self.picker.message.connect(self.statusBar().showMessage)
        session.subscribe(self._refresh)
        self._refresh()
        self.statusBar().showMessage("Software preview only: nothing is sent to the keyboard.")

    # --- refresh from state -----------------------------------------------------------------------------------
    def _refresh(self) -> None:
        self.keyboard.refresh()
        self.info.refresh(self.preview.key_colors(self.session.scene))
        self.picker.refresh()
        self.layers.refresh()
        self.toolbar.refresh()
        self.scenes.refresh()
        mark = "*" if self.session.is_dirty else ""
        self.setWindowTitle(f"{self.session.scene.name}{mark} — LayerLight")

    # --- actions ----------------------------------------------------------------------------------------------
    def save(self) -> bool:
        try:
            self.session.save()
        except EditorError as e:
            self.dialogs.error(str(e))
            return False
        self.statusBar().showMessage(f"Saved '{self.session.scene.name}'")
        return True

    def confirm_discard(self) -> bool:
        """True if the open scene may be replaced: nothing unsaved, or the user chose Save (and it worked) or Discard."""
        if not self.session.is_dirty or not self._has_content():
            return True
        choice = self.dialogs.ask_unsaved(f"Save changes to '{self.session.scene.name}'?")
        if choice == "save":
            return self.save()
        return choice == "discard"

    def _has_content(self) -> bool:
        """An untouched new scene (no history, never saved) has nothing worth asking about."""
        return self.session.is_persisted or self.session.can_undo or self.session.can_redo

    def closeEvent(self, ev) -> None:
        ev.accept() if self.confirm_discard() else ev.ignore()
