"""Application entry point. Software only: it builds the editor from the device profile and the default scene storage and shows the
window. It does not import or open any HID/USB code, and nothing is sent to a keyboard at startup or at any later time."""
from __future__ import annotations

import sys


def build_session(directory=None):
    """EditorSession on the URX Core75 SE profile with the default scene storage (device check enabled)."""
    from src.app import EditorSession, default_scene_storage
    from src.devices import URX_CORE75_SE_ID, get_profile
    return EditorSession(get_profile(URX_CORE75_SE_ID), default_scene_storage(directory))


def main(argv=None) -> int:
    from PySide6.QtWidgets import QApplication
    from .main_window import MainWindow
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("LayerLight")
    win = MainWindow(build_session())
    win.show()
    return app.exec()
