"""Application theme: one style, drawn from a dark or a light set of colors.

Qt's documentation recommends a QStyle for the production look of an
application and keeps style sheets for prototypes, so LedgerStyle draws
the few controls that differ from Fusion and every color comes from the
active Tokens. Switching mode swaps the colors, never the drawing code.

tests/test_theme.py checks the contrast of every pair used here.
"""

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QProxyStyle, QStyle

MODE_DARK = "dark"
MODE_LIGHT = "light"
VALID_MODES = (MODE_DARK, MODE_LIGHT)
KEY = "ui/theme"
DEFAULT_MODE = MODE_DARK

RADIUS = 7.0
CONTROL_HEIGHT = 34
FIELD_PADDING = 5
# Dynamic property marking the one main action of a panel.
PRIMARY = "primary"


@dataclass(frozen=True)
class Tokens:
    """Every color the interface uses, named by its job."""

    window: str
    sidebar: str
    surface: str  # cards and panels
    raised: str  # fields, buttons, the current row
    line: str  # decorative separators
    field_line: str  # borders that mark something as interactive
    text: str
    muted: str
    accent: str
    accent_track: str
    accent_text: str  # text on an accent fill
    done: str
    done_track: str
    empty_track: str
    danger: str


DARK = Tokens(
    window="#15171B",
    sidebar="#101216",
    surface="#1D2026",
    raised="#272B33",
    line="#30353F",
    field_line="#7E8591",
    text="#ECEAE4",
    muted="#A0A5AF",
    accent="#D9B26A",
    accent_track="#3D3626",
    accent_text="#1A1712",
    done="#5CBFA3",
    done_track="#20382F",
    empty_track="#3A404B",
    danger="#F0938A",
)
LIGHT = Tokens(
    window="#F3F1EC",
    sidebar="#E8E5DD",
    surface="#FFFFFF",
    raised="#F1EEE7",
    line="#DBD6CB",
    field_line="#827C70",
    text="#1F1D19",
    muted="#5D594F",
    accent="#835C12",
    accent_track="#EBDDBF",
    accent_text="#FFFFFF",
    done="#1B7A62",
    done_track="#CBE6DD",
    empty_track="#DDD8CD",
    danger="#A8322A",
)
_TOKENS = {MODE_DARK: DARK, MODE_LIGHT: LIGHT}
_active = DARK


def tokens() -> Tokens:
    """The colors of the active mode, for custom-painted widgets."""
    return _active


def read_mode() -> str:
    """The persisted theme mode, falling back to dark."""
    value = QSettings().value(KEY, DEFAULT_MODE)
    return value if value in VALID_MODES else DEFAULT_MODE


def write_mode(mode: str) -> None:
    QSettings().setValue(KEY, mode)


def apply_mode(app: QApplication, mode: str) -> None:
    """Apply the style and the requested colors to the application."""
    global _active
    if mode not in VALID_MODES:
        raise ValueError(f"unknown theme mode {mode!r}")
    _active = _TOKENS[mode]
    app.setStyle(LedgerStyle())
    app.setPalette(palette_for(_active))


def scaled_font(delta: float = 0.0, weight: QFont.Weight | None = None) -> QFont:
    """The user's application font, larger or smaller by some points."""
    font = QFont(QApplication.font())
    font.setPointSizeF(max(6.0, font.pointSizeF() + delta))
    if weight is not None:
        font.setWeight(weight)
    return font


def palette_for(colors: Tokens) -> QPalette:
    role = QPalette.ColorRole
    palette = QPalette()
    for target, value in (
        (role.Window, colors.window),
        (role.WindowText, colors.text),
        (role.Base, colors.surface),
        (role.AlternateBase, colors.surface),
        (role.Text, colors.text),
        (role.PlaceholderText, colors.muted),
        (role.Button, colors.raised),
        (role.ButtonText, colors.text),
        (role.BrightText, colors.danger),
        (role.ToolTipBase, colors.raised),
        (role.ToolTipText, colors.text),
        (role.Highlight, colors.accent_track),
        (role.HighlightedText, colors.text),
        (role.Accent, colors.accent),
        (role.Link, colors.accent),
        (role.Light, colors.raised),
        (role.Midlight, colors.line),
        (role.Mid, colors.line),
        (role.Dark, colors.line),
        (role.Shadow, colors.sidebar),
    ):
        palette.setColor(target, QColor(value))
    for target in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(
            QPalette.ColorGroup.Disabled, target, QColor(colors.field_line)
        )
    return palette


class LedgerStyle(QProxyStyle):
    """Fusion with rounded, flat controls and a clear focus ring."""

    def __init__(self):
        super().__init__("Fusion")

    def pixelMetric(self, metric, option=None, widget=None):
        if metric in (
            QStyle.PixelMetric.PM_IndicatorWidth,
            QStyle.PixelMetric.PM_IndicatorHeight,
        ):
            return 18
        if metric == QStyle.PixelMetric.PM_ScrollBarExtent:
            return 12
        if metric == QStyle.PixelMetric.PM_CheckBoxLabelSpacing:
            return 8
        if metric == QStyle.PixelMetric.PM_DefaultFrameWidth and isinstance(
            widget, QPlainTextEdit
        ):
            # Room for the rounded border around the square text area.
            return 5
        return super().pixelMetric(metric, option, widget)

    def sizeFromContents(self, kind, option, size, widget=None):
        result = super().sizeFromContents(kind, option, size, widget)
        contents = QStyle.ContentsType
        height = max(CONTROL_HEIGHT, result.height())
        if kind == contents.CT_PushButton:
            # As wide as the text needs, without Fusion's 80-pixel minimum.
            return QSize(size.width() + 28, height)
        if kind in (contents.CT_ComboBox, contents.CT_SpinBox):
            return QSize(result.width() + FIELD_PADDING, height)
        if kind == contents.CT_LineEdit:
            return QSize(result.width(), height)
        return result

    def subControlRect(self, control, option, sub_control, widget=None):
        rect = super().subControlRect(control, option, sub_control, widget)
        sub = QStyle.SubControl
        if (
            control == QStyle.ComplexControl.CC_ComboBox
            and sub_control == sub.SC_ComboBoxEditField
        ) or (
            control == QStyle.ComplexControl.CC_SpinBox
            and sub_control == sub.SC_SpinBoxEditField
        ):
            return rect.adjusted(FIELD_PADDING, 0, 0, 0)
        return rect

    def drawPrimitive(self, element, option, painter, widget=None):
        primitive = QStyle.PrimitiveElement
        colors = tokens()
        rect = QRectF(option.rect)
        if element == primitive.PE_PanelButtonCommand:
            _draw_button(painter, rect, option.state, _is_primary(widget))
        elif element == primitive.PE_FrameFocusRect:
            _outline(painter, rect.adjusted(1, 1, -1, -1), colors.accent, 2.0)
        elif element == primitive.PE_PanelLineEdit:
            # Spin boxes and combo boxes draw the panel around their own
            # frameless line edit.
            if option.lineWidth > 0:
                _draw_field(painter, rect, option.state)
        elif element == primitive.PE_FrameLineEdit:
            pass
        elif element in (
            primitive.PE_IndicatorCheckBox,
            primitive.PE_IndicatorItemViewItemCheck,
        ):
            _draw_check_box(painter, rect, option.state)
        elif element == primitive.PE_Frame:
            _draw_field(painter, rect, option.state)
        elif element == primitive.PE_FrameGroupBox:
            _fill(painter, rect, colors.surface, 10.0)
        else:
            super().drawPrimitive(element, option, painter, widget)

    def drawControl(self, element, option, painter, widget=None):
        control = QStyle.ControlElement
        colors = tokens()
        if element == control.CE_PushButtonLabel and _is_primary(widget):
            if option.state & QStyle.StateFlag.State_Enabled:
                palette = QPalette(option.palette)
                palette.setColor(
                    QPalette.ColorRole.ButtonText, QColor(colors.accent_text)
                )
                option.palette = palette
        if element in (control.CE_HeaderSection, control.CE_HeaderEmptyArea):
            painter.fillRect(option.rect, QColor(colors.surface))
            painter.fillRect(
                option.rect.adjusted(0, option.rect.height() - 1, 0, 0),
                QColor(colors.line),
            )
            return
        super().drawControl(element, option, painter, widget)

    def drawComplexControl(self, control, option, painter, widget=None):
        complex_control = QStyle.ComplexControl
        sub = QStyle.SubControl
        colors = tokens()
        if control == complex_control.CC_ComboBox:
            _draw_field(painter, QRectF(option.rect), option.state)
            arrow = self.subControlRect(
                control, option, sub.SC_ComboBoxArrow, widget
            )
            _chevron(painter, QRectF(arrow).center(), 4.0, down=True)
        elif control == complex_control.CC_SpinBox:
            _draw_field(painter, QRectF(option.rect), option.state)
            for part, down in ((sub.SC_SpinBoxUp, False), (sub.SC_SpinBoxDown, True)):
                area = self.subControlRect(control, option, part, widget)
                _chevron(painter, QRectF(area).center(), 3.0, down=down)
        elif control == complex_control.CC_ScrollBar:
            if option.maximum <= option.minimum:
                return  # nothing to scroll
            slider = QRectF(
                self.subControlRect(control, option, sub.SC_ScrollBarSlider, widget)
            ).adjusted(3, 3, -3, -3)
            hovered = option.state & QStyle.StateFlag.State_MouseOver
            _fill(
                painter,
                slider,
                colors.muted if hovered else colors.field_line,
                min(slider.width(), slider.height()) / 2,
            )
        else:
            super().drawComplexControl(control, option, painter, widget)


def shows_focus(state) -> bool:
    """Whether to draw a focus ring: only once the keyboard is in use."""
    flag = QStyle.StateFlag
    return bool(state & flag.State_HasFocus) and bool(
        state & flag.State_KeyboardFocusChange
    )


def _is_primary(widget) -> bool:
    return widget is not None and bool(widget.property(PRIMARY))


def _field_color(state) -> str:
    focused = state & QStyle.StateFlag.State_HasFocus
    return tokens().accent if focused else tokens().field_line


def _fill(painter: QPainter, rect: QRectF, color: str, radius: float) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(rect, radius, radius)
    painter.restore()


def _outline(painter: QPainter, rect: QRectF, color: str, width: float) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), width))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    inset = width / 2
    painter.drawRoundedRect(
        rect.adjusted(inset, inset, -inset, -inset), RADIUS, RADIUS
    )
    painter.restore()


def _draw_field(painter: QPainter, rect: QRectF, state) -> None:
    _fill(painter, rect, tokens().raised, RADIUS)
    focused = state & QStyle.StateFlag.State_HasFocus
    _outline(painter, rect, _field_color(state), 2.0 if focused else 1.0)


def _draw_button(painter: QPainter, rect: QRectF, state, primary: bool) -> None:
    colors = tokens()
    flag = QStyle.StateFlag
    enabled = bool(state & flag.State_Enabled)
    if primary and enabled:
        fill = QColor(colors.accent)
        if state & flag.State_Sunken:
            fill = fill.darker(115)
        elif state & flag.State_MouseOver:
            fill = fill.lighter(108)
        _fill(painter, rect, fill.name(), RADIUS)
        return
    if state & flag.State_On:
        _fill(painter, rect, colors.accent_track, RADIUS)
        _outline(painter, rect, colors.accent, 1.0)
        return
    pressed = enabled and state & flag.State_Sunken
    hovered = enabled and state & flag.State_MouseOver
    _fill(painter, rect, colors.line if pressed or hovered else colors.raised, RADIUS)
    _outline(painter, rect, colors.field_line if enabled else colors.line, 1.0)


def _draw_check_box(painter: QPainter, rect: QRectF, state) -> None:
    colors = tokens()
    side = min(rect.width(), rect.height(), 18.0)
    box = QRectF(0, 0, side, side)
    box.moveCenter(rect.center())
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    checked = state & QStyle.StateFlag.State_On
    enabled = state & QStyle.StateFlag.State_Enabled
    edge = colors.accent if checked and enabled else colors.field_line
    painter.setPen(QPen(QColor(edge), 1.5))
    painter.setBrush(QColor(edge if checked else colors.window))
    painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), 4, 4)
    if checked:
        draw_check_mark(painter, box.center(), side * 0.42, colors.accent_text)
    painter.restore()


def draw_check_mark(
    painter: QPainter, center: QPointF, size: float, color: str
) -> None:
    """A check mark that fits in a circle of the given radius."""
    pen = QPen(QColor(color), max(1.6, size * 0.3))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawPolyline(
        [
            QPointF(center.x() - size * 0.5, center.y() + size * 0.05),
            QPointF(center.x() - size * 0.12, center.y() + size * 0.42),
            QPointF(center.x() + size * 0.55, center.y() - size * 0.4),
        ]
    )


def _chevron(painter: QPainter, center: QPointF, size: float, *, down: bool) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(tokens().muted), 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    tip = size / 2 if down else -size / 2
    painter.drawPolyline(
        [
            QPointF(center.x() - size, center.y() - tip),
            QPointF(center.x(), center.y() + tip),
            QPointF(center.x() + size, center.y() - tip),
        ]
    )
    painter.restore()
