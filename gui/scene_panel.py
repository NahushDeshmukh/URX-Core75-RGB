"""Left sidebar: saved scenes (new / open / rename / delete). Deleting asks for confirmation. Scene files live in the approved
default storage location; this panel only calls the EditorSession."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from src.app import EditorError, EditorSession

from .dialogs import Dialogs
from . import theme


class ScenePanel(QWidget):
    def __init__(self, session: EditorSession, dialogs: Dialogs, confirm_discard, parent=None):
        """`confirm_discard()` -> True if it is fine to replace the open scene (it asks about unsaved changes)."""
        super().__init__(parent)
        self.session, self.dialogs, self._confirm_discard = session, dialogs, confirm_discard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        head = QLabel("SCENES")
        head.setObjectName("heading")
        lay.addWidget(head)
        self.new_btn = QPushButton("New scene")
        self.new_btn.setObjectName("primary")
        lay.addWidget(self.new_btn)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.open_btn, self.rename_btn, self.delete_btn = QPushButton("Open"), QPushButton("Rename"), QPushButton("Delete")
        self.delete_btn.setObjectName("danger")
        for b in (self.open_btn, self.rename_btn, self.delete_btn):
            row.addWidget(b)
        lay.addLayout(row)
        self.where = QLabel(str(session.storage.directory))
        self.where.setObjectName("muted")
        self.where.setWordWrap(True)
        self.where.setToolTip("Scenes are stored here (per-user application data, outside the project).")
        lay.addWidget(self.where)
        self.new_btn.clicked.connect(self.new_scene)
        self.open_btn.clicked.connect(self.open_selected)
        self.list.itemDoubleClicked.connect(lambda _i: self.open_selected())
        self.rename_btn.clicked.connect(self.rename)
        self.delete_btn.clicked.connect(self.delete_selected)
        self.list.currentItemChanged.connect(lambda *_: self._buttons())
        self.refresh()

    def refresh(self) -> None:
        keep = self.selected_id()
        self.list.clear()
        for s in self.session.list_saved():
            item = QListWidgetItem(s.name if s.error is None else f"{s.scene_id}  (unreadable)")
            item.setData(Qt.UserRole, s.scene_id)
            item.setData(Qt.UserRole + 1, s.error)
            if s.error:
                item.setForeground(QColor(theme.DANGER))
                item.setToolTip(s.error)
            elif s.scene_id == self.session.scene.scene_id:
                item.setText(item.text() + "  •")
            self.list.addItem(item)
            if s.scene_id == keep:
                self.list.setCurrentItem(item)
        self._buttons()

    def selected_id(self) -> str | None:
        it = self.list.currentItem()
        return None if it is None else it.data(Qt.UserRole)

    def _selected_ok(self) -> bool:
        it = self.list.currentItem()
        return it is not None and it.data(Qt.UserRole + 1) is None

    def _buttons(self) -> None:
        self.open_btn.setEnabled(self._selected_ok())
        self.rename_btn.setEnabled(self._selected_ok())
        self.delete_btn.setEnabled(self.list.currentItem() is not None)

    # --- actions ---------------------------------------------------------------------------------------------
    def new_scene(self) -> None:
        if self._confirm_discard():
            self.session.new_scene()

    def open_selected(self) -> None:
        sid = self.selected_id()
        if sid is None or not self._selected_ok() or not self._confirm_discard():
            return
        try:
            self.session.load_scene(sid)
        except EditorError as e:
            self.dialogs.error(str(e))

    def rename(self) -> None:
        """Rename the selected saved scene (display name only; its id and file name do not change)."""
        sid = self.selected_id()
        if sid is None or not self._selected_ok():
            return
        current = next((s.name for s in self.session.list_saved() if s.scene_id == sid), "")
        name = self.dialogs.ask_text("Rename scene", "New name:", current or "")
        if name is None:
            return
        try:
            if sid == self.session.scene.scene_id:
                self.session.rename(name)
                if not self.session.is_dirty or self.session.is_persisted:
                    self.session.save()
            else:
                self.session.storage.rename(sid, name)
        except (EditorError, Exception) as e:      # storage/validation errors become a message, never a crash
            self.dialogs.error(str(e))
        self.refresh()

    def delete_selected(self) -> None:
        sid = self.selected_id()
        if sid is None:
            return
        if not self.dialogs.confirm("Delete scene", f"Delete the saved scene '{sid}'? This cannot be undone."):
            return
        try:
            self.session.delete_scene(sid)
        except EditorError as e:
            self.dialogs.error(str(e))
        self.refresh()
