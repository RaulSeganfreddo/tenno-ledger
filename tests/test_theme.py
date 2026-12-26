"""Contrast of both color sets, and the style that draws with them."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollBar,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger.ui import theme

TEXT = 4.5  # WCAG 1.4.3
CONTROL = 3.0  # WCAG 1.4.11

PAIRS = [
    ("text", surface, TEXT)
    for surface in ("window", "sidebar", "surface", "raised", "accent_track")
]
PAIRS += [
    ("muted", surface, TEXT)
    for surface in ("window", "sidebar", "surface", "raised", "accent_track")
]
PAIRS += [
    ("accent_text", "accent", TEXT),
    ("accent", "sidebar", TEXT),
    ("danger", "surface", TEXT),
    # Borders that show where a field, button, or check box is.
    ("field_line", "window", CONTROL),
    ("field_line", "surface", CONTROL),
    ("field_line", "raised", CONTROL),
    # Selection outline and focus ring.
    ("accent", "raised", CONTROL),
    ("accent", "surface", CONTROL),
    # Progress bars and the "mastered" badge.
    ("accent", "accent_track", CONTROL),
    ("done", "done_track", CONTROL),
    ("done", "surface", CONTROL),
    ("surface", "done", CONTROL),
]


def _luminance(color: str) -> float:
    channels = [int(color[start : start + 2], 16) / 255 for start in (1, 3, 5)]
    linear = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_contrast_helper_matches_the_definition() -> None:
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert contrast("#777777", "#777777") == pytest.approx(1.0)


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize(("front", "back", "minimum"), PAIRS)
def test_color_pairs_are_readable(mode, front, back, minimum) -> None:
    colors = theme.DARK if mode == "dark" else theme.LIGHT
    ratio = contrast(getattr(colors, front), getattr(colors, back))
    assert ratio >= minimum, f"{front} on {back}: {ratio:.2f}"


@pytest.mark.parametrize("mode", theme.VALID_MODES)
def test_style_draws_every_control_state(qtbot, mode) -> None:
    app = QApplication.instance()
    try:
        theme.apply_mode(app, mode)
        assert theme.tokens() is (theme.DARK if mode == "dark" else theme.LIGHT)
        window = QWidget()
        qtbot.addWidget(window)
        layout = QVBoxLayout(window)
        primary = QPushButton("Primary")
        primary.setProperty(theme.PRIMARY, True)
        checked = QPushButton("Checked")
        checked.setCheckable(True)
        checked.setChecked(True)
        disabled = QPushButton("Disabled")
        disabled.setEnabled(False)
        box = QCheckBox("Box")
        box.setChecked(True)
        combo = QComboBox()
        combo.addItem("One")
        for widget in (
            primary,
            checked,
            disabled,
            box,
            QCheckBox("Empty"),
            combo,
            QLineEdit("text"),
            QSpinBox(),
            QPlainTextEdit("notes"),
        ):
            layout.addWidget(widget)
        window.show()
        assert window.grab().isNull() is False
        assert primary.sizeHint().height() >= theme.CONTROL_HEIGHT
    finally:
        theme.apply_mode(app, theme.DEFAULT_MODE)


def test_unknown_mode_is_refused(qtbot) -> None:
    with pytest.raises(ValueError):
        theme.apply_mode(QApplication.instance(), "sepia")


def test_a_scroll_bar_without_range_is_not_drawn(qtbot) -> None:
    app = QApplication.instance()
    theme.apply_mode(app, theme.MODE_DARK)
    bar = QScrollBar(Qt.Orientation.Vertical)
    qtbot.addWidget(bar)
    bar.resize(12, 200)

    def colors() -> set[int]:
        image = bar.grab().toImage()
        return {image.pixel(6, y) for y in range(0, image.height(), 5)}

    bar.setRange(0, 0)
    assert len(colors()) == 1
    bar.setRange(0, 100)
    assert len(colors()) > 1
