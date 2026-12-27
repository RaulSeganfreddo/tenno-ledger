"""Star Chart page: missions, Junctions, and Intrinsics by star system.

What a profile import confirmed is shown as text and cannot be changed here.
Everything else can be marked by hand, with a check box, or with a number
field for an Intrinsic. A mark is saved at once and is one step of the same
undo history as equipment edits.

Rows are updated in place: a rebuild would delete the control that is
sending the edit, and would make a row vanish under the pointer.
"""

import sqlite3
from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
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
from tenno_ledger.ui.editing import ProgressEditor
from tenno_ledger.ui.widgets import NumberField, literal, text_label

COLUMNS = ("Name", "Type", "Points", "Progress", "Steel Path", "Mastery left")
_WIDTHS = (0, 90, 120, 230, 140, 110)  # the name takes the rest
_PROGRESS = COLUMNS.index("Progress")
_STEEL_PATH = COLUMNS.index("Steel Path")
_ROW_HEIGHT = 38  # room for the number field and the focus outline around it
# Data of the first column: a row's source id, or a group row's label.
_SOURCE_ROLE = Qt.ItemDataRole.UserRole
_GROUP_ROLE = Qt.ItemDataRole.UserRole + 1
_CHECK_ROLE = Qt.ItemDataRole.CheckStateRole
_WRITE_ERRORS = (
    database.DatabaseError,
    database.ProgressValidationError,
    sqlite3.Error,
)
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
    "marked": ("Marked by you", lambda row: row.is_active and row.is_marked),
}


class StarChartPage(QWidget):
    """Every non-item source of Mastery, grouped, with a filter for the rest."""

    import_requested = Signal()

    def __init__(self, connection, editor: ProgressEditor, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._editor = editor
        self._groups: list[SourceGroup] = []
        self._rows: dict[str, SourceOverviewRow] = {}
        # The tree rows and number fields that exist now, by source id.
        self._items: dict[str, QTreeWidgetItem] = {}
        self._fields: dict[str, NumberField] = {}
        self._flushing = False
        self._flush_failure = ""
        self._queued_failure = ""  # its dialog is not open yet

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
        self._editor.sources_changed.connect(self._sources_changed)
        self.refresh()

    def _build_tree(self) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setHeaderLabels(COLUMNS)
        tree.setAccessibleName("Missions, Junctions, and Intrinsics")
        tree.setFrameShape(QFrame.Shape.NoFrame)
        tree.viewport().setAutoFillBackground(False)
        tree.setUniformRowHeights(True)
        # Cell by cell, so that the arrow keys reach both check boxes and
        # Space toggles the one in the current cell.
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        tree.setAllColumnsShowFocus(False)
        tree.itemChanged.connect(self._item_changed)
        tree.itemActivated.connect(self._item_activated)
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
        self._read(has_sources and imported)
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

    def _read(self, listed: bool = True) -> None:
        rows = database.source_overview(self._connection) if listed else []
        self._rows = {row.source_id: row for row in rows}
        self._groups = source_groups(rows)

    def _group_items(self) -> list[QTreeWidgetItem]:
        return [
            self._tree.topLevelItem(number)
            for number in range(self._tree.topLevelItemCount())
        ]

    def _open_groups(self) -> set[str]:
        return {
            item.data(0, _GROUP_ROLE)
            for item in self._group_items()
            if item.isExpanded()
        }

    def _filter_changed(self, *_args) -> None:
        # A filter picks a few rows, so they are shown at once.
        if self._show.currentData() == "all":
            self._fill(set())
        else:
            self._fill({group.label for group in self._groups})

    def _fill(self, open_groups: set[str]) -> None:
        _label, accepts = SHOW_FILTERS[self._show.currentData()]
        # A number still being typed is saved while its row exists: removing a
        # focused field would send it in the middle of the rebuild.
        failure = self.flush()
        if failure:
            self._report(failure)
        self._items.clear()
        self._fields.clear()
        self._tree.clear()
        for group in self._groups:
            rows = [row for row in group.rows if accepts(row)]
            if not rows:
                continue
            item = self._add_group(group, self._tree.topLevelItemCount())
            for row in rows:
                self._add_row(item, item.childCount(), row)
            item.setExpanded(group.label in open_groups)
        self._show_view()

    def _show_view(self) -> None:
        if not self._groups:
            self._views.setCurrentWidget(self._empty)
        elif self._tree.topLevelItemCount() == 0:
            self._views.setCurrentWidget(self._nothing_left)
        else:
            self._views.setCurrentWidget(self._tree)

    def _add_group(self, group: SourceGroup, position: int) -> QTreeWidgetItem:
        item = _tree_item(_group_texts(group), bold=True)
        item.setData(0, _GROUP_ROLE, group.label)
        self._tree.insertTopLevelItem(position, item)
        return item

    def _add_row(
        self, parent: QTreeWidgetItem, position: int, row: SourceOverviewRow
    ) -> None:
        item = _tree_item(("",) * len(COLUMNS))
        item.setData(0, _SOURCE_ROLE, row.source_id)
        parent.insertChild(position, item)
        self._items[row.source_id] = item
        if _has_field(row):
            self._add_field(item, row)
        self._render(row.source_id)

    def _add_field(self, item: QTreeWidgetItem, row: SourceOverviewRow) -> None:
        field = NumberField(f"Rank of {row.name}", row.max_level)
        field.setMinimum(row.confirmed_level)
        field.setPrefix("Rank ")
        field.valueChanged.connect(
            lambda value, source_id=row.source_id: self._set_rank(source_id, value)
        )
        # The margin keeps the outline of the current cell visible.
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(5, 2, 5, 2)
        layout.addWidget(field)
        holder.setFocusProxy(field)
        self._fields[row.source_id] = field
        self._tree.setItemWidget(item, _PROGRESS, holder)

    def _render(self, source_id: str) -> None:
        """Show one row as stored, without sending it back as an edit."""
        row = self._rows[source_id]
        item = self._items[source_id]
        field = self._fields.get(source_id)
        with QSignalBlocker(self._tree):
            for column, text in enumerate(_row_texts(row)):
                item.setText(column, text)
            for column, state in _check_states(row).items():
                item.setData(column, _CHECK_ROLE, state)
            if field is not None:
                item.setText(_PROGRESS, "")  # the field covers the cell
        if field is not None:
            marked = ", marked by you" if row.level_marked else ""
            with QSignalBlocker(field):
                field.setSuffix(f" / {row.max_level}{marked}")
                field.show_value(row.level)

    def _sources_changed(self, source_ids: list[str]) -> None:
        """Update the edited rows, their groups, and the summary in place."""
        if not self._groups:
            return  # nothing is listed; the next refresh() reads it
        self._read()
        for source_id in source_ids:
            if source_id in self._items:
                self._render(source_id)
            else:
                self._show_again(source_id)
        groups = {group.label: group for group in self._groups}
        with QSignalBlocker(self._tree):
            for item in self._group_items():
                label = item.data(0, _GROUP_ROLE)
                # A group can lose its last source that counts and keep a row.
                group = groups.get(label, SourceGroup(label, False, ()))
                for column, text in enumerate(_group_texts(group)):
                    item.setText(column, text)
        self._summary.setText(_summary_text(self._groups))
        self._show_view()

    def _show_again(self, source_id: str) -> None:
        """Insert a row the filter left out, once an undo makes it match."""
        _label, accepts = SHOW_FILTERS[self._show.currentData()]
        row = self._rows.get(source_id)
        if row is None or not accepts(row):
            return
        labels = [group.label for group in self._groups]
        for number, group in enumerate(self._groups):
            ids = [member.source_id for member in group.rows]
            if source_id not in ids:
                continue
            shown = {item.data(0, _GROUP_ROLE): item for item in self._group_items()}
            parent = shown.get(group.label)
            if parent is None:
                position = sum(label in shown for label in labels[:number])
                parent = self._add_group(group, position)
                parent.setExpanded(True)
            earlier = ids[: ids.index(source_id)]
            position = sum(
                parent.child(child).data(0, _SOURCE_ROLE) in earlier
                for child in range(parent.childCount())
            )
            self._add_row(parent, position, row)

    # --- Marking -----------------------------------------------------------

    def _item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        """A check box was toggled; the page blocks its own changes."""
        row = self._rows.get(item.data(0, _SOURCE_ROLE))
        if row is None or column not in (_PROGRESS, _STEEL_PATH):
            return
        if item.data(column, _CHECK_ROLE) is None:
            return
        checked = item.checkState(column) == Qt.CheckState.Checked
        if column == _STEEL_PATH:
            if checked == row.steel_path_marked:
                return
            label = (
                f"Marked {row.name} as completed on the Steel Path"
                if checked
                else f"Removed the Steel Path mark of {row.name}"
            )
            self._save(row.source_id, label, steel_path=checked)
        elif checked != row.level_marked:
            if checked:
                label = f"Marked {row.name} as completed"
                level = row.max_level
            else:
                # Without the normal mode there is no Steel Path mark either.
                marks = "marks" if row.steel_path_marked else "mark"
                label = f"Removed the {marks} of {row.name}"
                level = row.confirmed_level
            self._save(row.source_id, label, level=level)

    def _set_rank(self, source_id: str, value: int) -> None:
        row = self._rows[source_id]
        label = (
            f"Marked {row.name} as rank {value}"
            if value > row.confirmed_level
            else f"Removed the mark of {row.name}"
        )
        self._save(source_id, label, level=value, merge_key=f"{source_id}:rank")

    def _save(
        self,
        source_id: str,
        label: str,
        *,
        level: int | None = None,
        steel_path: bool | None = None,
        merge_key: str | None = None,
    ) -> None:
        """Store one mark; a control never shows what was not stored."""
        try:
            changed = self._editor.apply_sources(
                label,
                [source_id],
                lambda: database.set_source_marks(
                    self._connection, source_id, level=level, steel_path=steel_path
                ),
                announce=True,
                merge_key=merge_key,
            )
        except _WRITE_ERRORS as exc:
            self._restore_control(source_id)
            self._report(f"The mark was not saved, so nothing was changed.\n\n{exc}")
            return
        if not changed:
            self._restore_control(source_id)

    def _restore_control(self, source_id: str) -> None:
        try:
            self._read()
        except sqlite3.Error:
            pass  # keep showing what was read last
        if source_id in self._rows:
            self._render(source_id)

    def _report(self, message: str) -> None:
        if self._flushing:
            self._flush_failure = message
            return
        # After the control's signal has returned: a dialog inside it would
        # take the focus away in the middle of the edit.
        self._queued_failure = message
        QTimer.singleShot(0, self, self._show_queued_failure)

    def _show_queued_failure(self) -> None:
        message, self._queued_failure = self._queued_failure, ""
        if message:
            QMessageBox.critical(self, "Nothing was changed", literal(message))

    def flush(self) -> str:
        """Save a number still being typed; return why that failed, or "".

        A click on another control takes the focus and so saves the number
        just before this runs. A failure of that save, not shown yet, is
        returned as well, and the caller reports it instead of the dialog.
        """
        self._flushing = True
        self._flush_failure, self._queued_failure = self._queued_failure, ""
        try:
            for field in list(self._fields.values()):
                field.interpretText()
        finally:
            self._flushing = False
        return self._flush_failure

    def _item_activated(self, item: QTreeWidgetItem, column: int) -> None:
        """Enter on an Intrinsic's progress moves into its number field.

        Enter pressed inside a field arrives here as well, for the current
        cell, which can be in another row: the focus must stay where it is.
        """
        if self.focusWidget() is not self._tree:
            return
        holder = self._tree.itemWidget(item, column)
        if holder is not None:
            holder.setFocus(Qt.FocusReason.TabFocusReason)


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


def _has_field(row: SourceOverviewRow) -> bool:
    """An Intrinsic below its confirmed maximum, which can still be marked."""
    return is_intrinsic(row) and row.is_active and row.confirmed_level < row.max_level


def _mode_text(confirmed: bool, marked: bool) -> str:
    if confirmed:
        return "Completed"
    return "Marked by you" if marked else "Not completed"


def _check_states(row: SourceOverviewRow) -> dict[int, Qt.CheckState | None]:
    """The check box of each cell, or None where there is none.

    Confirmed progress has no control, and a source the catalog dropped can
    only lose a mark.
    """

    def state(confirmed: bool, marked: bool) -> Qt.CheckState | None:
        if confirmed or not (marked or row.is_active):
            return None
        return Qt.CheckState.Checked if marked else Qt.CheckState.Unchecked

    if is_intrinsic(row):
        removable = not row.is_active and row.level_marked
        return {_PROGRESS: Qt.CheckState.Checked if removable else None}
    return {
        _PROGRESS: state(row.confirmed_level >= row.max_level, row.level_marked),
        _STEEL_PATH: state(row.confirmed_steel_path, row.steel_path_marked),
    }


def _row_texts(row: SourceOverviewRow) -> tuple[str, ...]:
    if is_intrinsic(row):
        points = f"{row.points_per_level:,} per rank"
        marked = ", marked by you" if row.level_marked else ""
        progress = f"Rank {min(row.level, row.max_level)} / {row.max_level}{marked}"
        steel_path = ""
    else:
        points = f"{row.points_per_level:,}"
        progress = _mode_text(row.confirmed_level >= row.max_level, row.level_marked)
        steel_path = _mode_text(row.confirmed_steel_path, row.steel_path_marked)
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
        f"are not listed. Mark what you have played since your last import; "
        f"what an import confirmed cannot be changed here."
    )
