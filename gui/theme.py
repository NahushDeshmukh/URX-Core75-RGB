"""Dark theme: colours and the application stylesheet. Restrained: flat surfaces, one accent colour, compact controls."""

BG = "#121418"
PANEL = "#1a1d23"
PANEL_ALT = "#21252c"
BORDER = "#2c313a"
TEXT = "#e4e7ec"
MUTED = "#8a919d"
ACCENT = "#4da3ff"
DANGER = "#ff5d5d"
OK = "#3ddc84"
WARN = "#f5a524"

CASE = "#0e1013"
CASE_BORDER = "#2a2e36"
UNMAPPED_FILL = "#22252b"
UNMAPPED_BORDER = "#3a3f49"
UNMAPPED_TEXT = "#6f7580"
MAPPED_BORDER = "#566074"

STYLESHEET = f"""
* {{ font-family: "Segoe UI", "Inter", sans-serif; font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget#sidebar {{ background: {PANEL}; }}
QLabel#heading {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#error {{ color: {DANGER}; }}
QToolBar {{ background: {PANEL}; border: none; border-bottom: 1px solid {BORDER}; padding: 6px 10px; spacing: 8px; }}
QToolButton, QPushButton {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 12px; }}
QToolButton:hover, QPushButton:hover {{ border-color: {ACCENT}; }}
QToolButton:disabled, QPushButton:disabled {{ color: #5b616c; border-color: {PANEL_ALT}; }}
QPushButton#primary {{ background: {ACCENT}; color: #08111c; border-color: {ACCENT}; font-weight: 600; }}
QPushButton#primary:disabled {{ background: #27415e; color: #6b7c91; border-color: #27415e; }}
QPushButton#danger:hover {{ border-color: {DANGER}; color: {DANGER}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; padding: 4px 8px;
    selection-background-color: {ACCENT}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QProgressBar {{ background: {BORDER}; border: none; border-radius: 3px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {BORDER}; border-radius: 3px; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QLineEdit[invalid="true"] {{ border-color: {DANGER}; }}
QComboBox QAbstractItemView {{ background: {PANEL_ALT}; selection-background-color: {ACCENT}; selection-color: #08111c; }}
QListWidget {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; padding: 2px; outline: none; }}
QListWidget::item {{ padding: 5px 6px; border-radius: 4px; }}
QListWidget::item:selected {{ background: #243a55; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {ACCENT}; width: 12px; margin: -5px 0; border-radius: 6px; }}
QSlider::handle:horizontal:disabled {{ background: #4a505b; }}
QSplitter::handle {{ background: {BORDER}; }}
QStatusBar {{ background: {PANEL}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
QToolTip {{ background: {PANEL_ALT}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QLabel#chip {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 9px; padding: 1px 9px; }}
QLabel#chip[level="ok"] {{ color: {OK}; border-color: {OK}; }}
QLabel#chip[level="warn"] {{ color: {WARN}; border-color: {WARN}; }}
QLabel#chip[level="bad"] {{ color: {DANGER}; border-color: {DANGER}; }}
QLabel#chip[level="idle"] {{ color: {MUTED}; }}
QLabel#banner {{ border-radius: 6px; padding: 8px 10px; background: {PANEL_ALT}; border: 1px solid {BORDER}; }}
QLabel#banner[level="ok"] {{ border-color: {OK}; background: #12261b; }}
QLabel#banner[level="warn"] {{ border-color: {WARN}; background: #2b2210; }}
QLabel#banner[level="bad"] {{ border-color: {DANGER}; background: #2c1517; }}
QLabel#simbanner {{ background: #2b2210; color: {WARN}; border: 1px solid {WARN}; border-radius: 6px; padding: 4px 10px; font-weight: 600; }}
QFrame#simbox {{ border: 1px dashed {WARN}; border-radius: 6px; }}
QTableWidget {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; gridline-color: {BORDER}; outline: none; }}
QHeaderView::section {{ background: {PANEL_ALT}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px 6px; }}
QDockWidget {{ titlebar-close-icon: none; }}
QDockWidget::title {{ background: {PANEL}; padding: 6px 10px; border-top: 1px solid {BORDER}; color: {MUTED}; font-weight: 600; }}
"""
