"""Star Chart page: missions, Junctions, and Intrinsics by star system.

The page is read-only, because only a profile import changes this progress.
"""

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.account import SourceGroup, is_intrinsic, source_groups
from tenno_ledger.db import SourceOverviewRow
from tenno_ledger.models import MasterySourceKind
from tenno_ledger.ui.widgets import text_label

COLUMNS = ("Name", "Type", "Points", "Progress", "Steel Path", "Mastery left")
_WIDTHS = (0, 100, 130, 130, 130, 110)  # the name takes the rest
_ROW_HEIGHT = 32
KIND_LABELS = {
    MasterySourceKind.NODE: "Mission",
    MasterySourceKind.JUNCTION: "Junction",
    MasterySourceKind.INTRINSIC: "Intrinsic",
}


def _is_completed(row: SourceOverviewRow) -> bool:
    return row.level >= row.max_level


def _is_open_mission(row: SourceOverviewRow) -> bool:
    """A mission or Junction the game still has, as far as the catalog knows."""
    return row.is_active and not is_intrinsic(row)


# What each entry of the Show filter lets through.
SHOW_FILTERS: dict[str, tuple[str, Callable[[SourceOverviewRow], bool]]] = {
    "all": ("Everything", lambda row: True),
    "left": ("Still to do", lambda row: row.remaining_mastery > 0),
    "normal": (
        "Missions to complete",
        lambda row: _is_open_mission(row) and not _is_completed(row),
    ),
    "steel_path": (
        "Steel Path to complete",
        lambda row: _is_open_mission(row) and not row.steel_path,
    ),
}


class StarChartPage(QWidget):
    """Every non-item source of Mastery, grouped, with a filter for the rest."""

    import_requested = Signal()

    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._groups: list[SourceGroup] = []

        self._show = QComboBox()
        self._show.setAccessibleName("Show")
        for key, (label, _accepts) in SHOW_FILTERS.items():
            self._show.addItem(label, key)
        self._show.currentIndexChanged.connect(self._filter_changed)
        self._summary = text_label(muted=True, wrap=True)
        self._tree = self._build_tree()

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(text_label("Star Chart", delta=5, weight=QFont.Weight.DemiBold))
        top.addStretch(1)
        top.addWidget(self._show)

        self._views = QStackedWidget()
        self._views.addWidget(self._tree)
        self._nothing_left = _message("Nothing left to do here.")
        self._views.addWidget(self._nothing_left)
        self._empty = self._build_empty()
        self._views.addWidget(self._empty)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 12)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(self._summary)
        layout.addWidget(self._views, 1)
        self.refresh()

    def _build_tree(self) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setHeaderLabels(COLUMNS)
        tree.setAccessibleName("Missions, Junctions, and Intrinsics")
        tree.setFrameShape(QFrame.Shape.NoFrame)
        tree.viewport().setAutoFillBackground(False)
        tree.setUniformRowHeights(True)
        tree.setAllColumnsShowFocus(True)
        tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = tree.header()
        header.setStretchLastSection(False)
        header.setSectionsMovable(False)
        header.setMinimumSectionSize(60)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate(_WIDTHS):
            if width:
                tree.setColumnWidth(column, width)
        return tree

    def _build_empty(self) -> QWidget:
        self._empty_text = text_label(delta=2, wrap=True)
        self._empty_text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._import_button = QPushButton("Import Warframe profile…")
        self._import_button.clicked.connect(self.import_requested)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addStretch(1)
        layout.addWidget(self._empty_text)
        layout.addWidget(self._import_button, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(2)
        return page

    def refresh(self) -> None:
        """Read the sources again, keeping the filter and the open groups."""
        has_sources = database.has_mastery_sources(self._connection)
        imported = database.get_profile_import_state(self._connection) is not None
        # Without an import nothing is known: showing every mission as not
        # completed would be a claim.
        self._groups = (
            source_groups(database.source_overview(self._connection))
            if has_sources and imported
            else []
        )
        self._empty_text.setText(
            "Import your profile to see which missions, Junctions, and Intrinsics "
            "still give you Mastery."
            if has_sources
            else "The installed catalog has no Star Chart data. Build it again with "
            "the setup tools, as the README explains, and then import your profile."
        )
        self._import_button.setVisible(has_sources)
        self._show.setEnabled(bool(self._groups))
        self._summary.setVisible(bool(self._groups))
        self._summary.setText(_summary_text(self._groups))
        self._fill(self._open_groups())

    def _open_groups(self) -> set[str]:
        items = (
            self._tree.topLevelItem(number)
            for number in range(self._tree.topLevelItemCount())
        )
        return {item.text(0) for item in items if item.isExpanded()}

    def _filter_changed(self, *_args) -> None:
        # A filter picks a few rows, so they are shown at once.
        if self._show.currentData() == "all":
            self._fill(set())
        else:
            self._fill({group.label for group in self._groups})

    def _fill(self, open_groups: set[str]) -> None:
        _label, accepts = SHOW_FILTERS[self._show.currentData()]
        self._tree.clear()
        for group in self._groups:
            rows = [row for row in group.rows if accepts(row)]
            if not rows:
                continue
            item = _tree_item(_group_texts(group), bold=True)
            item.addChildren([_tree_item(_row_texts(row)) for row in rows])
            self._tree.addTopLevelItem(item)
            item.setExpanded(group.label in open_groups)
        if not self._groups:
            self._views.setCurrentWidget(self._empty)
        elif self._tree.topLevelItemCount() == 0:
            self._views.setCurrentWidget(self._nothing_left)
        else:
            self._views.setCurrentWidget(self._tree)


def _message(text: str) -> QWidget:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.addStretch(1)
    layout.addWidget(text_label(text, delta=2), 0, Qt.AlignmentFlag.AlignHCenter)
    layout.addStretch(2)
    return page


def _tree_item(texts: tuple[str, ...], *, bold: bool = False) -> QTreeWidgetItem:
    item = QTreeWidgetItem(list(texts))
    item.setSizeHint(0, QSize(0, _ROW_HEIGHT))
    if bold:
        for column in range(len(texts)):
            font = item.font(column)
            font.setWeight(QFont.Weight.DemiBold)
            item.setFont(column, font)
    return item


def _group_texts(group: SourceGroup) -> tuple[str, ...]:
    """The group's own numbers, whatever the filter hides."""
    rows = group.active_rows
    progress = steel_path = ""
    if rows and group.is_intrinsic:
        ranks = sum(min(row.level, row.max_level) for row in rows)
        progress = f"{ranks} / {sum(row.max_level for row in rows)}"
    elif rows:
        progress = f"{sum(map(_is_completed, rows))} / {len(rows)}"
        steel_path = f"{sum(row.steel_path for row in rows)} / {len(rows)}"
    return (
        group.label,
        "",
        "",
        progress,
        steel_path,
        f"{group.remaining_mastery:,}",
    )


def _row_texts(row: SourceOverviewRow) -> tuple[str, ...]:
    if is_intrinsic(row):
        points = f"{row.points_per_level:,} per rank"
        progress = f"Rank {min(row.level, row.max_level)} / {row.max_level}"
        steel_path = ""
    else:
        points = f"{row.points_per_level:,}"
        progress = "Completed" if _is_completed(row) else "Not completed"
        steel_path = "Completed" if row.steel_path else "Not completed"
    return (
        row.name if row.is_active else f"{row.name} (no longer in the catalog)",
        KIND_LABELS[row.kind],
        points,
        progress,
        steel_path,
        f"{row.remaining_mastery:,}",
    )


def _summary_text(groups: list[SourceGroup]) -> str:
    chart = [
        row
        for group in groups
        if not group.is_intrinsic
        for row in group.active_rows
    ]
    left = sum(group.remaining_mastery for group in groups)
    return (
        f"{sum(map(_is_completed, chart)):,} of {len(chart):,} missions and "
        f"Junctions completed, {sum(row.steel_path for row in chart):,} on the "
        f"Steel Path. {left:,} Mastery left here, Intrinsics included. Points "
        f"count once for each of the two modes; missions that give no Mastery "
        f"are not listed."
    )
