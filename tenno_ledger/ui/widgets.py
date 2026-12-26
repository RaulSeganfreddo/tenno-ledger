"""Small shared widgets and painting helpers."""

import html

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOption,
    QWidget,
)

from tenno_ledger.db import CatalogOverviewRow
from tenno_ledger.groups import GroupProgress, ItemState, item_state, rank_fraction
from tenno_ledger.ui import theme
from tenno_ledger.ui.images import ItemImages

CARD_RADIUS = 10.0


def text_label(
    text: str = "",
    *,
    delta: float = 0.0,
    weight: QFont.Weight | None = None,
    muted: bool = False,
    wrap: bool = False,
) -> QLabel:
    """A plain-text label; catalog text must never be parsed as markup."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if delta or weight is not None:
        label.setFont(theme.scaled_font(delta, weight))
    if muted:
        label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    label.setWordWrap(wrap)
    return label


def literal(text: str, limit: int = 2000) -> str:
    """Text for tooltips and message boxes, which guess whether it is markup.

    Escaping alone is not enough: without a tag Qt would take the result
    for plain text and show the escapes themselves.
    """
    if len(text) > limit:
        text = text[:limit] + "…"
    escaped = html.escape(text, quote=False)
    return "<p>" + escaped.replace("\n", "<br>") + "</p>"


class NumberField(QSpinBox):
    """A number that only changes on purpose.

    Values are saved at once, so the mouse wheel must not change one while
    the user scrolls past it, and typing "30" must not save 3 on the way.
    """

    def __init__(self, name: str, maximum: int = 0, parent=None):
        super().__init__(parent)
        self.setAccessibleName(name)
        self.setRange(0, maximum)
        self.setKeyboardTracking(False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def show_value(self, value: int) -> None:
        """Show a stored value, or the nearest one the field can show.

        setValue() raises on integers beyond 32 bits instead of limiting them.
        """
        self.setValue(max(self.minimum(), min(value, self.maximum())))

    def wheelEvent(self, event) -> None:
        event.ignore()

    def event(self, event) -> bool:
        # The inner line edit claims Ctrl+Z for its own text. That is only
        # wanted while a number is half typed; otherwise it undoes the edit.
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and event.matches(QKeySequence.StandardKey.Undo)
            and not self._is_typing()
        ):
            event.ignore()
            return False
        return super().event(event)

    def _is_typing(self) -> bool:
        special = self.specialValueText()
        if special and self.value() == self.minimum():
            return self.text() != special
        shown = self.textFromValue(self.value())
        return self.text() != f"{self.prefix()}{shown}{self.suffix()}"


def rank_text(row: CatalogOverviewRow) -> str:
    """The item's progress in words, so state never depends on color."""
    state = item_state(row)
    if state is ItemState.MASTERED:
        return "Mastered"
    if state is ItemState.IN_PROGRESS:
        return f"Rank {row.highest_credited_rank} / {row.max_rank}"
    if state is ItemState.NOT_STARTED:
        return "Not started"
    return "Not in catalog" if row.unresolved else "Not counted"


def paint_meter(
    painter: QPainter, rect: QRectF, fraction: float, *, done: bool = False
) -> None:
    """A rounded progress bar; the track says 'empty' when nothing is filled."""
    colors = theme.tokens()
    radius = rect.height() / 2
    if done:
        fill, track = colors.done, colors.done_track
    elif fraction > 0:
        fill, track = colors.accent, colors.accent_track
    else:
        fill, track = colors.accent, colors.empty_track
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(track))
    painter.drawRoundedRect(rect, radius, radius)
    if fraction > 0:
        filled = QRectF(rect)
        filled.setWidth(max(rect.height(), rect.width() * min(1.0, fraction)))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(filled, radius, radius)


def paint_item_image(
    painter: QPainter,
    rect: QRectF,
    images: ItemImages,
    row: CatalogOverviewRow,
    *,
    dimmed: bool = False,
) -> None:
    """The item's image centered in rect, or its initial when there is none."""
    ratio = painter.device().devicePixelRatioF()
    pixmap = images.pixmap(row.item_id, int(rect.width()), ratio)
    painter.save()
    if dimmed:
        painter.setOpacity(0.5)
    if pixmap is not None:
        size = pixmap.deviceIndependentSize()
        painter.drawPixmap(
            QPointF(
                rect.center().x() - size.width() / 2,
                rect.center().y() - size.height() / 2,
            ),
            pixmap,
        )
    else:
        colors = theme.tokens()
        side = rect.width() * 0.6
        circle = QRectF(0, 0, side, side)
        circle.moveCenter(rect.center())
        painter.setPen(QPen(QColor(colors.field_line), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(circle)
        font = theme.scaled_font()
        font.setPixelSize(max(8, int(side * 0.45)))
        painter.setFont(font)
        painter.setPen(QColor(colors.muted))
        painter.drawText(
            circle, Qt.AlignmentFlag.AlignCenter, row.name[:1].upper() or "?"
        )
    painter.restore()


class Meter(QWidget):
    """A progress bar without text; the caller shows the numbers."""

    def __init__(self, height: int = 8, parent=None):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.fraction = 0.0
        self.done = False

    def set_progress(self, fraction: float, *, done: bool = False) -> None:
        self.fraction = max(0.0, min(1.0, fraction))
        self.done = done
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_meter(painter, QRectF(self.rect()), self.fraction, done=self.done)


class Card(QFrame):
    """A rounded surface that groups related content."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.tokens().surface))
        painter.drawRoundedRect(QRectF(self.rect()), CARD_RADIUS, CARD_RADIUS)


class ItemImage(QWidget):
    """One item's image on a raised tile."""

    def __init__(self, images: ItemImages, side: int, parent=None):
        super().__init__(parent)
        self._images = images
        self._row: CatalogOverviewRow | None = None
        self.setFixedSize(side, side)

    def set_row(self, row: CatalogOverviewRow | None) -> None:
        self._row = row
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.tokens().raised))
        rect = QRectF(self.rect())
        painter.drawRoundedRect(rect, CARD_RADIUS, CARD_RADIUS)
        if self._row is not None:
            margin = self.width() * 0.06
            paint_item_image(
                painter,
                rect.adjusted(margin, margin, -margin, -margin),
                self._images,
                self._row,
            )


class _RowButton(QAbstractButton):
    """A full-width row that acts as a button, by mouse or keyboard."""

    def __init__(self, height: int, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self) -> QSize:
        return QSize(280, self.minimumHeight())

    def _begin(self) -> QPainter:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = theme.tokens()
        rect = QRectF(self.rect())
        if self.underMouse() or self.isDown():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors.raised))
            painter.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
        option = QStyleOption()
        option.initFrom(self)
        if theme.shows_focus(option.state):
            painter.setPen(QPen(QColor(colors.accent), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                rect.adjusted(1, 1, -1, -1), theme.RADIUS, theme.RADIUS
            )
        return painter


class GroupRow(_RowButton):
    """One catalog group: name, meter, and mastered count."""

    def __init__(self, parent=None):
        super().__init__(34, parent)
        self.progress: GroupProgress | None = None

    def set_progress(self, progress: GroupProgress) -> None:
        self.progress = progress
        self.setText(progress.group.label)
        self.setAccessibleName(
            f"{progress.group.label}: {progress.mastered} of {progress.total} mastered"
        )
        self.update()

    def paintEvent(self, event) -> None:
        painter = self._begin()
        if self.progress is None:
            return
        colors = theme.tokens()
        progress = self.progress
        rect = QRectF(self.rect()).adjusted(8, 0, -8, 0)
        metrics = self.fontMetrics()
        name_width = metrics.horizontalAdvance("Companion weapons") + 16
        count_width = metrics.horizontalAdvance("000 / 000") + 12
        middle = Qt.AlignmentFlag.AlignVCenter
        painter.setPen(QColor(colors.text))
        painter.drawText(rect, middle, progress.group.label)
        painter.setPen(QColor(colors.muted))
        painter.drawText(
            rect,
            middle | Qt.AlignmentFlag.AlignRight,
            f"{progress.mastered} / {progress.total}",
        )
        bar = QRectF(
            rect.left() + name_width,
            rect.center().y() - 4,
            rect.width() - name_width - count_width,
            8,
        )
        if bar.width() > 16:
            paint_meter(
                painter,
                bar,
                progress.mastered / progress.total,
                done=progress.mastered == progress.total,
            )


class ItemRow(_RowButton):
    """One item with image, name, rank, and meter."""

    def __init__(self, images: ItemImages, parent=None):
        super().__init__(58, parent)
        self._images = images
        self.row: CatalogOverviewRow | None = None

    def set_row(self, row: CatalogOverviewRow) -> None:
        self.row = row
        self.setText(row.name)
        self.setAccessibleName(f"{row.name}: {rank_text(row)}")
        self.update()

    def paintEvent(self, event) -> None:
        painter = self._begin()
        if self.row is None:
            return
        colors = theme.tokens()
        rect = QRectF(self.rect()).adjusted(5, 5, -8, -5)
        tile = QRectF(rect.left(), rect.top(), rect.height(), rect.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors.raised))
        painter.drawRoundedRect(tile, 8, 8)
        paint_item_image(
            painter, tile.adjusted(3, 3, -3, -3), self._images, self.row
        )
        text = QRectF(
            tile.right() + 12, rect.top(), rect.right() - tile.right() - 12, 30
        )
        middle = Qt.AlignmentFlag.AlignVCenter
        status = rank_text(self.row)
        metrics = self.fontMetrics()
        painter.setPen(QColor(colors.muted))
        painter.drawText(text, middle | Qt.AlignmentFlag.AlignRight, status)
        painter.setPen(QColor(colors.text))
        room = int(text.width()) - metrics.horizontalAdvance(status) - 12
        painter.drawText(
            text,
            middle,
            metrics.elidedText(self.row.name, Qt.TextElideMode.ElideRight, room),
        )
        paint_meter(
            painter,
            QRectF(text.left(), text.bottom() + 4, text.width(), 5),
            rank_fraction(self.row),
        )


class UndoBar(QFrame):
    """A short notice with an Undo button that never blocks the window.

    It hides by itself; Ctrl+Z keeps working after that.
    """

    undo_requested = Signal()
    SHOWN_FOR_MS = 9000

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = text_label()
        undo = QPushButton("Undo")
        undo.clicked.connect(self.undo_requested)
        close = QPushButton("Dismiss")
        close.clicked.connect(self.hide)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 9, 9, 9)
        layout.setSpacing(10)
        layout.addWidget(self._text)
        layout.addWidget(undo)
        layout.addWidget(close)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def text(self) -> str:
        return self._text.text()

    def announce(self, text: str) -> None:
        self._text.setText(text)
        self.setAccessibleName(text)
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        self._timer.start(self.SHOWN_FOR_MS)

    def place(self) -> None:
        """Keep the bar at the bottom center of its parent."""
        parent = self.parentWidget()
        if parent is not None:
            self.move(
                max(0, (parent.width() - self.width()) // 2),
                max(0, parent.height() - self.height() - 18),
            )

    def paintEvent(self, event) -> None:
        colors = theme.tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors.field_line), 1))
        painter.setBrush(QColor(colors.raised))
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
            CARD_RADIUS,
            CARD_RADIUS,
        )


def draw_done_badge(painter: QPainter, center: QPointF, radius: float) -> None:
    """The filled circle with a check mark that means 'mastered'."""
    colors = theme.tokens()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(colors.done))
    painter.drawEllipse(center, radius, radius)
    theme.draw_check_mark(painter, center, radius * 0.8, colors.surface)


def is_selected(state) -> bool:
    return bool(state & QStyle.StateFlag.State_Selected)
