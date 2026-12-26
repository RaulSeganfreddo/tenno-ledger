"""Catalog page: a searchable grid or list of equipment with a side panel.

The page shows domain data only; all SQL access and Mastery arithmetic
happen in the db module behind explicit operations.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace

from PySide6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QItemSelectionRange,
    QModelIndex,
    QPointF,
    QRectF,
    QSettings,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListView,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.db import CatalogOverviewRow
from tenno_ledger.groups import (
    GROUPS,
    ItemState,
    group_of,
    is_tracked,
    item_state,
    rank_fraction,
    ranks_left,
)
from tenno_ledger.ui import theme
from tenno_ledger.ui.editing import ProgressEditor
from tenno_ledger.ui.images import ItemImages
from tenno_ledger.ui.item_panel import WIDTH as PANEL_WIDTH
from tenno_ledger.ui.item_panel import ItemPanel
from tenno_ledger.ui.widgets import (
    draw_done_badge,
    is_selected,
    literal,
    paint_item_image,
    paint_meter,
    rank_text,
    text_label,
)

ROW_ROLE = Qt.ItemDataRole.UserRole

COL_NAME = 0
COL_CATEGORY = 1
COL_STATUS = 2
COL_MASTERY = 3
COL_OWNED = 4
COL_PRIORITY = 5
COLUMNS = ("Name", "Category", "Status", "Mastery", "Owned", "Priority")

VIEW_KEY = "catalog/view"
SORT_KEY = "catalog/sort"
VIEW_GRID = "grid"
VIEW_LIST = "list"

_LAST = 10**6

# What each entry of the Show filter lets through.
SHOW_FILTERS: dict[str, tuple[str, Callable[[CatalogOverviewRow], bool]]] = {
    "tracked": ("Tracked", is_tracked),
    "owned": ("Owned", lambda row: row.owned and not row.ignored),
    "not_owned": ("Not owned", lambda row: is_tracked(row) and not row.owned),
    "ignored": ("Ignored", lambda row: row.ignored),
    "uncounted": (
        "Not counted for Mastery",
        lambda row: row.is_mastery_counted is False,
    ),
    "missing": (
        "Not in catalog",
        lambda row: row.unresolved or row.is_active is False,
    ),
    "all": ("Everything", lambda row: True),
}

SORTS: dict[str, tuple[str, Callable[[CatalogOverviewRow], tuple]]] = {
    "name": ("Name", lambda row: (row.name.casefold(),)),
    "closest": (
        "Closest to mastered",
        # Mastered items have nothing left to do, so they go last.
        lambda row: (ranks_left(row) or _LAST, row.name.casefold()),
    ),
    "priority": (
        "Priority",
        lambda row: (-(row.priority or 0), row.name.casefold()),
    ),
    "requirement": (
        "Required MR",
        lambda row: (row.mastery_requirement or 0, row.name.casefold()),
    ),
}

_COLUMN_SORT: dict[int, Callable[[CatalogOverviewRow], object]] = {
    COL_NAME: lambda row: row.name.casefold(),
    COL_CATEGORY: lambda row: group_of(row).label,
    COL_STATUS: rank_fraction,
    COL_MASTERY: lambda row: row.earned_mastery,
    COL_OWNED: lambda row: row.owned,
    COL_PRIORITY: lambda row: row.priority or 0,
}


@dataclass(frozen=True)
class CatalogQuery:
    """Everything that decides which rows are visible, and in what order."""

    group: str | None = None
    state: ItemState | None = None
    show: str = "tracked"
    search: str = ""
    sort: str = "name"


def _ranges(numbers: list[int]) -> list[tuple[int, int]]:
    """Group row numbers into runs of consecutive rows."""
    runs: list[tuple[int, int]] = []
    for number in sorted(set(numbers)):
        if runs and number == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], number)
        else:
            runs.append((number, number))
    return runs


class CatalogModel(QAbstractTableModel):
    """The visible catalog rows, filtered and sorted in plain Python.

    One pass over the overview is faster than a proxy model calling back
    into Python for every row and comparison.
    """

    owned_toggled = Signal(object, bool)

    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._query = CatalogQuery()
        self._all: list[CatalogOverviewRow] = []
        self._rows: list[CatalogOverviewRow] = []
        self._column_sort: tuple[int, Qt.SortOrder] | None = None
        self.state_counts: dict[ItemState | None, int] = {}
        self.reload()

    @property
    def query(self) -> CatalogQuery:
        return self._query

    def reload(self) -> None:
        """Read everything again and apply the query from scratch."""
        self._all = database.catalog_overview(self._connection)
        self._apply()

    def set_query(self, query: CatalogQuery) -> None:
        if query != self._query:
            self._query = query
            self._apply()

    def update_items(self, item_ids: list[str]) -> bool:
        """Refresh edited rows; return whether the visible list was rebuilt.

        Edited rows keep their place until the query changes, even when
        their state or sort key no longer fits. Otherwise the item being
        edited would jump away under the pointer. An edit that changes
        what the Show filter lets through does rebuild the list.
        """
        previous = {row.item_id for row in self._matching()}
        self._all = database.catalog_overview(self._connection)
        if {row.item_id for row in self._matching()} != previous:
            self._apply()
            return True
        fresh = {row.item_id: row for row in self._all}
        edited = set(item_ids)
        for number, row in enumerate(self._rows):
            if row.item_id in edited:
                self._rows[number] = fresh[row.item_id]
                self.dataChanged.emit(
                    self.index(number, 0), self.index(number, len(COLUMNS) - 1)
                )
        self._count_states()
        return False

    def row_at(self, number: int) -> CatalogOverviewRow:
        return self._rows[number]

    def rows(self) -> list[CatalogOverviewRow]:
        return list(self._rows)

    def number_of(self, item_id: str) -> int | None:
        for number, row in enumerate(self._rows):
            if row.item_id == item_id:
                return number
        return None

    def contains(self, item_id: str) -> bool:
        return any(row.item_id == item_id for row in self._all)

    def _matching(self) -> list[CatalogOverviewRow]:
        """Rows accepted by every filter except the state filter."""
        query = self._query
        accepts = SHOW_FILTERS[query.show][1]
        words = query.search.casefold().split()
        return [
            row
            for row in self._all
            if accepts(row)
            and (query.group is None or group_of(row).key == query.group)
            and all(word in row.name.casefold() for word in words)
        ]

    def _apply(self) -> None:
        self.beginResetModel()
        rows = self._matching()
        if self._query.state is not None:
            rows = [row for row in rows if item_state(row) is self._query.state]
        self._rows = rows
        self._sort_rows()
        self._count_states()
        self.endResetModel()

    def _count_states(self) -> None:
        matching = self._matching()
        counts: dict[ItemState | None, int] = {state: 0 for state in ItemState}
        for row in matching:
            state = item_state(row)
            if state is not None:
                counts[state] += 1
        counts[None] = len(matching)
        self.state_counts = counts

    # --- Qt model interface ----------------------------------------------

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
            return COLUMNS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.column() == COL_OWNED:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def sort(self, column: int, order=Qt.SortOrder.AscendingOrder) -> None:
        """Sort by a table column, or by the query again for column -1.

        The column stays in effect while the user searches and filters.
        """
        self._column_sort = (column, order) if column in _COLUMN_SORT else None
        self.layoutAboutToBeChanged.emit()
        before = self.persistentIndexList()
        ids = [self._rows[index.row()].item_id for index in before]
        self._sort_rows()
        places = {row.item_id: number for number, row in enumerate(self._rows)}
        self.changePersistentIndexList(
            before,
            [
                self.index(places[item_id], index.column())
                for item_id, index in zip(ids, before)
            ],
        )
        self.layoutChanged.emit()

    def _sort_rows(self) -> None:
        self._rows.sort(key=SORTS[self._query.sort][1])
        if self._column_sort is not None:
            column, order = self._column_sort
            self._rows.sort(
                key=_COLUMN_SORT[column],
                reverse=order == Qt.SortOrder.DescendingOrder,
            )

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        if role == ROW_ROLE:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(row, column)
        if role == Qt.ItemDataRole.CheckStateRole and column == COL_OWNED:
            return Qt.CheckState.Checked if row.owned else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.AccessibleTextRole and column == COL_NAME:
            return f"{row.name}, {rank_text(row)}"
        if role == Qt.ItemDataRole.ToolTipRole and column == COL_NAME:
            return literal(row.name)
        if role == Qt.ItemDataRole.FontRole and (
            row.unresolved or row.is_active is False
        ):
            font = QFont()
            font.setItalic(True)
            return font
        return None

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if (
            not index.isValid()
            or index.column() != COL_OWNED
            or role != Qt.ItemDataRole.CheckStateRole
        ):
            return False
        # The page owns saving, so the change can be undone like any other.
        self.owned_toggled.emit(
            self._rows[index.row()], Qt.CheckState(value) == Qt.CheckState.Checked
        )
        return True

    @staticmethod
    def _display(row: CatalogOverviewRow, column: int) -> str:
        if column == COL_NAME:
            suffix = ""
            if row.unresolved:
                suffix = " (not in catalog)"
            elif row.is_active is False:
                suffix = " (inactive)"
            return row.name + suffix
        if column == COL_CATEGORY:
            return "" if row.unresolved else group_of(row).label
        if column == COL_STATUS:
            return rank_text(row)
        if column == COL_MASTERY:
            if row.mastered is None:
                return "–"
            return f"{row.earned_mastery:,} / {row.max_mastery:,}"
        if column == COL_PRIORITY:
            return "" if row.priority is None else str(row.priority)
        return ""


class ItemCardDelegate(QStyledItemDelegate):
    """Paints one grid card: image, name, status, and rank meter."""

    MIN_WIDTH = 146
    HEIGHT = 184
    IMAGE = 96

    def __init__(self, images: ItemImages, view: QListView):
        super().__init__(view)
        self._images = images
        self._view = view

    def sizeHint(self, option, index) -> QSize:
        # Cards share the row's width, so no gap is left at the right.
        width = self._view.viewport().width() - 1
        columns = max(1, width // self.MIN_WIDTH)
        return QSize(max(self.MIN_WIDTH, width // columns), self.HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        row: CatalogOverviewRow = index.data(ROW_ROLE)
        colors = theme.tokens()
        state = item_state(row)
        selected = is_selected(option.state)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focused = theme.shows_focus(option.state)
        card = QRectF(option.rect).adjusted(5, 5, -5, -5)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors.raised if selected or hovered else colors.surface))
        painter.drawRoundedRect(card, 9, 9)
        if selected or focused:
            pen = QPen(QColor(colors.accent), 2)
            if not selected:
                pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(card.adjusted(1, 1, -1, -1), 9, 9)

        paint_item_image(
            painter,
            QRectF(
                card.center().x() - self.IMAGE / 2,
                card.top() + 9,
                self.IMAGE,
                self.IMAGE,
            ),
            self._images,
            row,
            dimmed=state is not ItemState.MASTERED and row.highest_credited_rank == 0,
        )
        if state is ItemState.MASTERED:
            draw_done_badge(
                painter, QPointF(card.right() - 15, card.top() + 15), 8
            )

        font = QFont(option.font)
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)
        text = QRectF(card.left() + 10, card.top() + 108, card.width() - 20, 21)
        middle = Qt.AlignmentFlag.AlignVCenter
        painter.setPen(QColor(colors.text))
        painter.drawText(
            text,
            middle,
            painter.fontMetrics().elidedText(
                row.name, Qt.TextElideMode.ElideRight, int(text.width())
            ),
        )
        font.setWeight(QFont.Weight.Normal)
        font.setPointSizeF(max(6.0, font.pointSizeF() - 1))
        painter.setFont(font)
        painter.setPen(QColor(colors.muted))
        painter.drawText(text.translated(0, 19), middle, rank_text(row))
        if state is not None:
            paint_meter(
                painter,
                QRectF(text.left(), card.bottom() - 14, text.width(), 4),
                rank_fraction(row),
                done=state is ItemState.MASTERED,
            )
        painter.restore()


class _GridView(QListView):
    """Lays its cards out again when its width changes.

    The number of columns changes with the width, which moves every card,
    so the current one is brought back into view if it was visible.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._follow = QTimer(self)
        self._follow.setSingleShot(True)
        self._follow.timeout.connect(self._show_current)

    def resizeEvent(self, event) -> None:
        current = self.currentIndex()
        was_visible = current.isValid() and self.viewport().rect().intersects(
            self.visualRect(current)
        )
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.scheduleDelayedItemsLayout()
            if was_visible:
                self._follow.start(0)

    def _show_current(self) -> None:
        self.scrollTo(self.currentIndex())


class CatalogPage(QWidget):
    """Filters on top, grid or list in the middle, item panel at the side."""

    # An explanation to show for a moment.
    notice = Signal(str)

    def __init__(
        self,
        connection,
        editor: ProgressEditor | None = None,
        images: ItemImages | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._connection = connection
        self._editor = editor if editor is not None else ProgressEditor(connection, self)
        self._images = images if images is not None else ItemImages()
        self._model = CatalogModel(connection, self)
        self._model.owned_toggled.connect(
            lambda row, owned: self._set_owned([row], owned)
        )

        self._title = text_label("Catalog", delta=5, weight=QFont.Weight.DemiBold)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search by name (Ctrl+F)")
        self._search.setClearButtonEnabled(True)
        self._search.setTextMargins(6, 0, 4, 0)
        self._search.setMinimumWidth(90)
        self._search.textChanged.connect(self._query_changed)
        self._search.installEventFilter(self)
        self._show = _combo("Show", SHOW_FILTERS, self._query_changed)
        self._sort = _combo("Sort", SORTS, self._query_changed)

        settings = QSettings()
        saved_sort = self._sort.findData(settings.value(SORT_KEY))
        if saved_sort >= 0:
            # The query is built once, after every filter exists.
            with QSignalBlocker(self._sort):
                self._sort.setCurrentIndex(saved_sort)

        self._views = QStackedWidget()
        self._grid = self._build_grid()
        self._table = self._build_table()
        self._views.addWidget(self._grid)
        self._views.addWidget(self._table)
        self._views.addWidget(self._build_no_results())
        self._view = self._grid

        self._view_buttons: dict[str, QPushButton] = {}
        view_group = QButtonGroup(self)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self._title)
        top.addSpacing(8)
        top.addWidget(self._search, 1)
        top.addWidget(self._sort)
        self._top_layout = top
        for key, text in ((VIEW_GRID, "Grid"), (VIEW_LIST, "List")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, key=key: self.set_view(key))
            view_group.addButton(button)
            top.addWidget(button)
            self._view_buttons[key] = button

        self._state_buttons: dict[ItemState | None, QPushButton] = {}
        state_group = QButtonGroup(self)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        for state in (None, *ItemState):
            button = QPushButton()
            button.setCheckable(True)
            button.clicked.connect(self._query_changed)
            state_group.addButton(button)
            filters.addWidget(button)
            self._state_buttons[state] = button
        self._state_buttons[None].setChecked(True)
        filters.addStretch(1)
        filters.addWidget(self._show)
        self._filters_layout = filters
        # A narrow window moves Show and Sort to a line of their own.
        self._narrow_line = QHBoxLayout()
        self._narrow_line.setSpacing(8)
        self._is_narrow = False

        main = QVBoxLayout()
        main.setContentsMargins(24, 20, 10, 0)
        main.setSpacing(12)
        main.addLayout(top)
        main.addLayout(filters)
        main.addLayout(self._narrow_line)
        main.addWidget(self._views, 1)

        self._panel = ItemPanel(connection, self._editor, self._images)
        self._panel.mark_mastered_requested.connect(self.mark_selected_mastered)
        self._panel.owned_requested.connect(self.set_selected_owned)
        self._panel.ignored_requested.connect(self.set_selected_ignored)
        self._panel.notice.connect(self.notice)
        # Queued: a message box must not open inside a selection change.
        self._panel.edit_lost.connect(
            self._report_lost_edit, Qt.ConnectionType.QueuedConnection
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(main, 1)
        layout.addWidget(self._panel)

        self._build_actions()
        self._editor.changed.connect(self._items_changed)
        self._group: str | None = None
        self.set_view(
            settings.value(VIEW_KEY)
            if settings.value(VIEW_KEY) in (VIEW_GRID, VIEW_LIST)
            else VIEW_GRID
        )
        self._query_changed()

    # --- Construction ----------------------------------------------------

    def _build_grid(self) -> QListView:
        view = _GridView()
        view.setModel(self._model)
        view.setViewMode(QListView.ViewMode.IconMode)
        view.setResizeMode(QListView.ResizeMode.Adjust)
        view.setMovement(QListView.Movement.Static)
        view.setUniformItemSizes(True)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        view.setItemDelegate(ItemCardDelegate(self._images, view))
        view.setMouseTracking(True)
        view.setAccessibleName("Catalog items")
        self._prepare_view(view)
        return view

    def _build_table(self) -> QTableView:
        view = QTableView()
        view.setModel(self._model)
        view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        view.setShowGrid(False)
        view.setAlternatingRowColors(True)
        view.setWordWrap(False)
        view.verticalHeader().setVisible(False)
        view.verticalHeader().setDefaultSectionSize(34)
        header = view.horizontalHeader()
        header.setHighlightSections(False)
        # Not setSortingEnabled(), which would sort at once and override
        # the order chosen in the Sort box.
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.sortIndicatorChanged.connect(self._model.sort)
        header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        for column, width in (
            (COL_CATEGORY, 150),
            (COL_STATUS, 104),
            (COL_MASTERY, 108),
            (COL_OWNED, 58),
            (COL_PRIORITY, 58),
        ):
            view.setColumnWidth(column, width)
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        view.setAccessibleName("Catalog items")
        self._prepare_view(view)
        return view

    def _prepare_view(self, view: QAbstractItemView) -> None:
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.viewport().setAutoFillBackground(False)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._open_context_menu)
        view.selectionModel().selectionChanged.connect(self._selection_changed)

    def _build_no_results(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addStretch(1)
        layout.addWidget(
            text_label("No items match these filters.", delta=2),
            0,
            Qt.AlignmentFlag.AlignHCenter,
        )
        clear = QPushButton("Clear filters")
        clear.clicked.connect(self.clear_filters)
        layout.addWidget(clear, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(2)
        return page

    def _build_actions(self) -> None:
        """Shortcuts and the context menu; both repeat visible buttons."""
        self._actions: dict[str, QAction] = {}
        for key, text, shortcut, slot in (
            ("mastered", "Mark as mastered", "Ctrl+M", self.mark_selected_mastered),
            ("owned", "Set as owned", "", lambda: self.set_selected_owned(True)),
            (
                "not_owned",
                "Set as not owned",
                "",
                lambda: self.set_selected_owned(False),
            ),
            ("ignore", "Ignore", "", lambda: self.set_selected_ignored(True)),
            ("track", "Stop ignoring", "", lambda: self.set_selected_ignored(False)),
        ):
            action = QAction(text, self)
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
                action.setShortcutContext(
                    Qt.ShortcutContext.WidgetWithChildrenShortcut
                )
            action.triggered.connect(lambda _checked=False, slot=slot: slot())
            self.addAction(action)
            self._actions[key] = action
        find = QAction("Search the catalog", self)
        find.setShortcut(QKeySequence.StandardKey.Find)
        find.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find.triggered.connect(self._focus_search)
        self.addAction(find)

    # --- Filters and views -----------------------------------------------

    def set_group(self, group: str | None, label: str = "Catalog") -> None:
        """Show one catalog group, or everything."""
        self._title.setText(label)
        self._group = group
        # Inside one group every row would repeat the same category.
        self._table.setColumnHidden(COL_CATEGORY, group is not None)
        self._query_changed()

    def set_state(self, state: ItemState | None) -> None:
        self._state_buttons[state].setChecked(True)
        self._query_changed()

    def clear_filters(self) -> None:
        self._search.clear()
        self._show.setCurrentIndex(0)
        self._state_buttons[None].setChecked(True)
        self._query_changed()

    def set_view(self, key: str) -> None:
        """Switch between grid and list, keeping the selection."""
        selected = self.selected_item_ids()
        self._view = self._grid if key == VIEW_GRID else self._table
        self._view_buttons[key].setChecked(True)
        QSettings().setValue(VIEW_KEY, key)
        self._show_current_view()
        self.select_items(selected)

    def _focus_search(self) -> None:
        self._search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._search.selectAll()

    def eventFilter(self, watched, event) -> bool:
        """Down or Enter in the search box moves on to the first result."""
        if (
            watched is self._search
            and event.type() == QEvent.Type.KeyPress
            and event.key()
            in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and self._model.rowCount()
        ):
            self.select_items([self._model.row_at(0).item_id])
            self._view.setFocus(Qt.FocusReason.OtherFocusReason)
            return True
        return super().eventFilter(watched, event)

    def _query_changed(self, *_args) -> None:
        state = next(
            state
            for state, button in self._state_buttons.items()
            if button.isChecked()
        )
        query = replace(
            self._model.query,
            group=self._group,
            state=state,
            show=self._show.currentData(),
            search=self._search.text().strip(),
            sort=self._sort.currentData(),
        )
        QSettings().setValue(SORT_KEY, query.sort)
        selected = self.selected_item_ids()
        if query.sort != self._model.query.sort:
            self._table.horizontalHeader().setSortIndicator(
                -1, Qt.SortOrder.AscendingOrder
            )
        self._model.set_query(query)
        self._after_reset(selected)
        if not self.selected_rows():
            self._view.scrollToTop()

    def _after_reset(self, selected: list[str]) -> None:
        """A model reset drops the selection; restore what is still visible."""
        self._update_counts()
        self._show_current_view()
        self.select_items(selected)
        self._selection_changed()

    def _show_current_view(self) -> None:
        empty = self._model.rowCount() == 0
        self._views.setCurrentWidget(self._views.widget(2) if empty else self._view)

    def _update_counts(self) -> None:
        names = {
            None: "All",
            ItemState.NOT_STARTED: "Not started",
            ItemState.IN_PROGRESS: "In progress",
            ItemState.MASTERED: "Mastered",
        }
        for state, button in self._state_buttons.items():
            button.setText(f"{names[state]}  {self._model.state_counts[state]:,}")

    def flush(self) -> str:
        """Save what is still being typed; say what could not be saved."""
        self._panel.flush()
        return self._panel.unsaved()

    def discard_unsaved(self) -> None:
        """Drop an edit that failed to save, after progress was replaced.

        Saving it now would overwrite what was just restored or imported.
        """
        unsaved = self._panel.unsaved()
        self._panel.discard()
        if unsaved:
            self._panel.edit_lost.emit(unsaved)

    def refresh(self) -> None:
        """Read the database again, keeping filters and selection."""
        selected = self.selected_item_ids()
        self._model.reload()
        self._after_reset(selected)

    def _narrowest_width(self) -> int:
        """Panel, margins, and the row of state buttons."""
        buttons = [
            button.sizeHint().width() for button in self._state_buttons.values()
        ]
        return PANEL_WIDTH + 34 + sum(buttons) + 8 * len(buttons)

    def minimumSizeHint(self) -> QSize:
        # The layout would report the width of the filters on one line and
        # keep the window from ever shrinking to the two-line form.
        return QSize(self._narrowest_width(), 360)

    def _one_line_width(self) -> int:
        """Page width from which Show and Sort need no line of their own."""
        longest = max(
            self._title.fontMetrics().horizontalAdvance(group.label)
            for group in GROUPS
        )
        views = sum(button.sizeHint().width() for button in self._view_buttons.values())
        sort = self._sort.sizeHint().width()
        top = PANEL_WIDTH + 34 + longest + 150 + sort + views + 5 * 8
        filters = self._narrowest_width() + self._show.sizeHint().width() + 8
        return max(top, filters)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        narrow = self.width() < self._one_line_width()
        if narrow == self._is_narrow:
            return
        self._is_narrow = narrow
        if narrow:
            self._filters_layout.removeWidget(self._show)
            self._top_layout.removeWidget(self._sort)
            self._narrow_line.addWidget(self._show, 1)
            self._narrow_line.addWidget(self._sort, 1)
        else:
            self._narrow_line.removeWidget(self._show)
            self._narrow_line.removeWidget(self._sort)
            self._filters_layout.addWidget(self._show)
            # Title, spacing, and search come first.
            self._top_layout.insertWidget(3, self._sort)

    # --- Selection -------------------------------------------------------

    def visible_item_ids(self) -> list[str]:
        return [row.item_id for row in self._model.rows()]

    def selected_rows(self) -> list[CatalogOverviewRow]:
        """Selected rows in the order shown."""
        numbers = {
            index.row() for index in self._view.selectionModel().selectedIndexes()
        }
        return [self._model.row_at(number) for number in sorted(numbers)]

    def selected_item_ids(self) -> list[str]:
        return [row.item_id for row in self.selected_rows()]

    def select_items(self, item_ids: list[str]) -> None:
        """Select exactly the given items, as far as they are visible."""
        numbers = [
            number
            for item_id in item_ids
            if (number := self._model.number_of(item_id)) is not None
        ]
        selection = self._view.selectionModel()
        flag = QItemSelectionModel.SelectionFlag
        # One change with whole ranges: selecting item by item would
        # update the panel once per item.
        chosen = QItemSelection()
        for first, last in _ranges(numbers):
            chosen.append(
                QItemSelectionRange(
                    self._model.index(first, 0), self._model.index(last, 0)
                )
            )
        selection.select(chosen, flag.ClearAndSelect | flag.Rows)
        if numbers:
            current = self._model.index(numbers[0], 0)
            selection.setCurrentIndex(current, flag.NoUpdate)
            self._view.scrollTo(current)

    def reveal(self, item_id: str) -> None:
        """Show and select one item, dropping filters that would hide it."""
        if self._model.contains(item_id):
            self.clear_filters()
            if self._model.number_of(item_id) is None:
                self._show.setCurrentIndex(self._show.findData("all"))
            self.select_items([item_id])

    def _selection_changed(self, *_args) -> None:
        # Save first: rows read before a save would show outdated values.
        self._panel.flush()
        rows = self.selected_rows()
        self._panel.show_rows(rows)
        states = {item_state(row) for row in rows}
        self._actions["mastered"].setEnabled(
            bool(states & {ItemState.NOT_STARTED, ItemState.IN_PROGRESS})
        )
        self._actions["owned"].setEnabled(any(not row.owned for row in rows))
        self._actions["not_owned"].setEnabled(any(row.owned for row in rows))
        self._actions["ignore"].setEnabled(any(not row.ignored for row in rows))
        self._actions["track"].setEnabled(any(row.ignored for row in rows))

    def _open_context_menu(self, position) -> None:
        if not self.selected_rows():
            return
        menu = QMenu(self)
        for action in self._actions.values():
            if action.isEnabled():
                menu.addAction(action)
        menu.exec(self._view.viewport().mapToGlobal(position))
        menu.deleteLater()

    # --- Edits -----------------------------------------------------------

    def mark_selected_mastered(self) -> None:
        rows = [
            row
            for row in self.selected_rows()
            if item_state(row) in (ItemState.NOT_STARTED, ItemState.IN_PROGRESS)
        ]
        self._apply(
            rows,
            "marked as mastered",
            lambda: database.mark_items_mastered(self._connection, rows),
        )

    def set_selected_owned(self, owned: bool) -> None:
        self._set_owned(self.selected_rows(), owned)

    def _set_owned(self, rows: list[CatalogOverviewRow], owned: bool) -> None:
        self._apply(
            rows,
            "set as owned" if owned else "set as not owned",
            lambda: database.set_owned_for_items(self._connection, rows, owned),
        )

    def set_selected_ignored(self, ignored: bool) -> None:
        rows = self.selected_rows()
        self._apply(
            rows,
            "ignored" if ignored else "tracked again",
            lambda: database.set_ignored_for_items(self._connection, rows, ignored),
        )

    def _apply(
        self, rows: list[CatalogOverviewRow], what: str, operation
    ) -> None:
        """Run one edit for the given rows and announce it with an undo."""
        if not rows:
            return
        self._panel.flush()
        subject = rows[0].name if len(rows) == 1 else f"{len(rows)} items"
        try:
            self._editor.apply(
                f"{subject} {what}",
                [row.item_id for row in rows],
                operation,
                announce=True,
            )
        except (
            database.DatabaseError,
            database.ProgressValidationError,
            sqlite3.Error,
        ) as exc:
            QMessageBox.critical(
                self,
                "Nothing was changed",
                literal(
                    f"The edit could not be saved, so no item was changed.\n\n{exc}"
                ),
            )
            self.refresh()

    def _report_lost_edit(self, message: str) -> None:
        QMessageBox.critical(self, "Change not saved", literal(message))

    def _items_changed(self, item_ids: list[str]) -> None:
        selected = self.selected_item_ids()
        if self._model.update_items(item_ids):
            self._after_reset(selected)
        else:
            self._update_counts()
            self._selection_changed()


def _combo(name: str, choices: dict, changed) -> QComboBox:
    """A combo box whose entries say what they do without a label."""
    combo = QComboBox()
    for key, (label, _function) in choices.items():
        combo.addItem(f"{name}: {label}", key)
    combo.setAccessibleName(name)
    combo.setSizeAdjustPolicy(
        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
    )
    combo.setMinimumContentsLength(11)
    # The open list still shows every entry in full.
    combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 24)
    combo.currentIndexChanged.connect(changed)
    return combo
