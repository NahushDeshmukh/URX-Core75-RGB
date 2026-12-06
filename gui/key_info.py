"""Selected-key information (read-only): what is selected, whether it is editable, and the mapping evidence level."""
from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from src.app import EditorSession, format_hex
from src.devices import Confidence

_LEVEL = {Confidence.PHYSICALLY_CONFIRMED: "physically confirmed (user-reported)",
          Confidence.CAPTURE_SUPPORTED: "capture-supported, not physically confirmed",
          Confidence.UNVERIFIED: "unverified"}


def describe_selection(session: EditorSession, colors: dict) -> tuple:
    """(title, detail) text for the current selection. Pure given the session and the preview colours."""
    sel, p = session.selection, session.profile
    if not sel:
        return "No key selected", "Click a key. Ctrl-click adds or removes keys."
    if len(sel) == 1:
        k = sel[0]
        if not p.has_mapping(k):
            return k, "No RGB mapping: this key is shown but cannot be edited."
        m = p.mapping(k)
        col = colors.get(m.key_id)
        return m.key_id, (f"LED {m.led_index} · buffer offset {m.buffer_offset}\n{_LEVEL[m.confidence]}\n"
                          f"Preview colour {format_hex(col) if col else '—'}")
    mapped, unmapped = session.selected_mapped, session.selected_unmapped
    detail = f"{len(mapped)} editable"
    if unmapped:
        detail += f" · {len(unmapped)} without RGB mapping (will be skipped)"
    return f"{len(sel)} keys selected", detail


class KeyInfo(QWidget):
    def __init__(self, session: EditorSession, parent=None):
        super().__init__(parent)
        self.session = session
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QLabel("SELECTION")
        head.setObjectName("heading")
        self.title = QLabel("")
        self.title.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.detail = QLabel("")
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        for w in (head, self.title, self.detail):
            lay.addWidget(w)

    def refresh(self, colors: dict) -> None:
        t, d = describe_selection(self.session, colors)
        self.title.setText(t)
        self.detail.setText(d)
