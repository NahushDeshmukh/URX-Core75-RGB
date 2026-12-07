"""User-facing prompts behind one small interface, so the window logic can be tested with a stub and never blocks on a real dialog."""
from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QInputDialog, QMessageBox, QWidget


class Dialogs:
    def __init__(self, parent: QWidget | None = None):
        self.parent = parent

    def confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self.parent, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def ask_text(self, title: str, label: str, default: str = "") -> str | None:
        text, ok = QInputDialog.getText(self.parent, title, label, text=default)
        return text if ok else None

    def ask_unsaved(self, text: str) -> str:
        """'save', 'discard' or 'cancel'."""
        box = QMessageBox(QMessageBox.Question, "Unsaved changes", text, parent=self.parent)
        save = box.addButton("Save", QMessageBox.AcceptRole)
        discard = box.addButton("Discard", QMessageBox.DestructiveRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        return "save" if clicked is save else "discard" if clicked is discard else "cancel"

    def error(self, text: str) -> None:
        QMessageBox.warning(self.parent, "LayerLight", text)

    def pick_color(self, initial=(255, 255, 255)):
        """(r, g, b) chosen in the colour dialog, or None if cancelled."""
        c = QColorDialog.getColor(QColor(*initial), self.parent, "Choose a colour")
        return (c.red(), c.green(), c.blue()) if c.isValid() else None
