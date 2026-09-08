"""Application theme: Fusion style with explicit dark or light palettes.

A native dark scheme is used by default. The palette approach is used
instead of QStyleHints.setColorScheme so the theme is deterministic on
every platform (including offscreen test environments).
"""

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

MODE_DARK = "dark"
MODE_LIGHT = "light"
VALID_MODES = (MODE_DARK, MODE_LIGHT)
KEY = "ui/theme"
DEFAULT_MODE = MODE_DARK


def read_mode() -> str:
    """The persisted theme mode, falling back to dark."""
    value = QSettings().value(KEY, DEFAULT_MODE)
    return value if value in VALID_MODES else DEFAULT_MODE


def write_mode(mode: str) -> None:
    QSettings().setValue(KEY, mode)


def apply_mode(app: QApplication, mode: str) -> None:
    """Apply Fusion with the requested palette to the application."""
    if mode not in VALID_MODES:
        raise ValueError(f"unknown theme mode {mode!r}")
    app.setStyle("Fusion")
    if mode == MODE_DARK:
        app.setPalette(_dark_palette())
    else:
        app.setPalette(app.style().standardPalette())


def _dark_palette() -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Base, QColor(42, 42, 42))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(42, 42, 42))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.Text, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(150, 150, 150))
    palette.setColor(QPalette.ColorRole.Button, QColor(53, 53, 53))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 0, 0))
    palette.setColor(QPalette.ColorRole.Link, QColor(42, 130, 218))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(42, 130, 218))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0))
    disabled = QPalette.ColorGroup.Disabled
    palette.setColor(
        disabled, QPalette.ColorRole.Text, QColor(120, 120, 120)
    )
    palette.setColor(
        disabled, QPalette.ColorRole.ButtonText, QColor(120, 120, 120)
    )
    palette.setColor(
        disabled, QPalette.ColorRole.WindowText, QColor(120, 120, 120)
    )
    return palette
