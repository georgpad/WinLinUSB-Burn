"""Look & feel: a dark 'forge' theme with an ember accent."""

from __future__ import annotations

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

ACCENT = "#ff7a1a"
ACCENT_DARK = "#d9600a"
BG = "#1e1f24"
SURFACE = "#272930"
SURFACE_2 = "#30323b"
BORDER = "#3c3f4a"
TEXT = "#e8e8ec"
MUTED = "#9a9cab"
DANGER = "#ff5c5c"
OK = "#4cd17a"

STYLESHEET = f"""
QWidget {{ color: {TEXT}; font-size: 10pt; }}
QMainWindow, QDialog {{ background: {BG}; }}
QGroupBox {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px;
    margin-top: 14px; padding: 12px 10px 10px 10px; font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {ACCENT};
}}
QLabel#muted {{ color: {MUTED}; }}
QLabel#title {{ font-size: 18pt; font-weight: 700; }}
QLabel#subtitle {{ color: {MUTED}; }}
QLabel#isoInfo {{ color: {MUTED}; padding: 2px 0; }}
QLabel#warning {{ color: #ffcc66; }}
QLabel#phase {{ font-weight: 600; }}
QComboBox, QLineEdit, QPlainTextEdit {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: {ACCENT};
}}
QComboBox:disabled, QLineEdit:disabled {{ color: {MUTED}; background: {SURFACE}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {SURFACE_2}; border: 1px solid {BORDER}; selection-background-color: {ACCENT}; }}
QPushButton, QToolButton {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px 14px;
}}
QPushButton:hover, QToolButton:hover {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {SURFACE_2}; }}
QPushButton#start {{
    background: {ACCENT}; color: #1b1b1b; font-weight: 700; border: none; padding: 8px 28px;
}}
QPushButton#start:hover {{ background: #ff8f3d; }}
QPushButton#start:disabled {{ background: #5a4433; color: #a08c7c; }}
QPushButton#danger {{ border-color: {DANGER}; color: {DANGER}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox:disabled {{ color: {MUTED}; }}
QProgressBar {{
    background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; height: 24px;
    text-align: center; color: {TEXT}; font-weight: 600;
}}
QProgressBar::chunk {{
    border-radius: 7px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT_DARK}, stop:1 #ffb347);
}}
QPlainTextEdit#log {{ font-family: monospace; font-size: 9pt; }}
QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER}; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Base, QColor(SURFACE_2))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(SURFACE))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(SURFACE_2))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#1b1b1b"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(SURFACE_2))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(MUTED))
    app.setPalette(pal)
    app.setStyleSheet(STYLESHEET)
