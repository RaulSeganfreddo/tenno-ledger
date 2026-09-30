"""Catalog page: searchable, filterable table of tracked equipment.

The page shows domain data only; all SQL access and Mastery arithmetic
happen in the db module behind explicit operations.
"""

import sqlite3

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.models import UserItemProgress
from tenno_ledger.ui.item_details import ItemDetailsDialog

RAW_ROLE = Qt.ItemDataRole.UserRole
IGNORED_ROLE = Qt.ItemDataRole.UserRole + 1

COL_NAME = 0
COL_CATEGORY = 1
COL_MASTERY = 2
COL_RANK = 3
COL_OWNED = 4
COL_MASTERED = 5
COL_PRIORITY = 6
COLUMNS = (
    "Name",
    "Category",
    "Mastery",
    "Rank",
    "Owned",
    "Mastered",
    "Priority",
)


class CatalogTableModel(QAbstractTableModel):
    """Table model over db.catalog_overview() rows."""

    def __init__(self, connection):
        super().__init__()
        self._connection = connection
        self._rows: list[database.CatalogOverviewRow] = []
        self.refresh()

    def refresh(self) -> None:
        self.beginResetModel()
        self._rows = database.catalog_overview(self._connection)
        self.endResetModel()

    def overview_row(self, row: int) -> database.CatalogOverviewRow:
        return self._rows[row]

    def categories(self) -> list[str]:
        """Distinct catalog categories, sorted, excluding unresolved rows."""
        return sorted(
            {row.category for row in self._rows if row.category is not None}
        )

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.column() == COL_OWNED:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        if role == RAW_ROLE:
            return self._raw(row, column)
        if role == IGNORED_ROLE:
            return row.ignored
        if column == COL_OWNED and role == Qt.ItemDataRole.CheckStateRole:
            return Qt.CheckState.Checked if row.owned else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.ToolTipRole:
            return row.item_id
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(row, column)
        if role == Qt.ItemDataRole.FontRole and (row.unresolved or row.is_active is False):
            font = QFont()
            font.setItalic(True)
            return font
        if role == Qt.ItemDataRole.ForegroundRole and (
            row.unresolved or row.is_active is False
        ):
            return QPalette().color(QPalette.ColorRole.PlaceholderText)
        return None

    def setData(self, index: QModelIndex, value, role=Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or index.column() != COL_OWNED:
            return False
        if role != Qt.ItemDataRole.CheckStateRole:
            return False
        row = self._rows[index.row()]
        owned = value == Qt.CheckState.Checked
        if not row.has_progress:
            database.upsert_progress(
                self._connection,
                UserItemProgress(item_id=row.item_id, owned=owned),
                policy=database.overview_policy(row),
                catalog_item=database.hint_catalog_item(row),
            )
        else:
            database.set_progress_owned(self._connection, row.item_id, owned)
        self._refresh_row(row.item_id)
        return True

    def _refresh_row(self, item_id: str) -> None:
        fresh = database.get_catalog_overview(self._connection, item_id)
        if fresh is None:
            self.refresh()
            return
        for row_number, row in enumerate(self._rows):
            if row.item_id == item_id:
                self._rows[row_number] = fresh
                self.dataChanged.emit(
                    self.index(row_number, 0),
                    self.index(row_number, len(COLUMNS) - 1),
                )
                return

    @staticmethod
    def _display(row: database.CatalogOverviewRow, column: int) -> str:
        if column == COL_NAME:
            suffix = ""
            if row.unresolved:
                suffix = " (unresolved)"
            elif row.is_active is False:
                suffix = " (inactive)"
            return row.name + suffix
        if column == COL_CATEGORY:
            return row.category if row.category is not None else "unresolved"
        if column == COL_MASTERY:
            if row.mastery_kind in (None, "none"):
                return "–"
            return f"{row.earned_mastery:,} / {row.max_mastery:,}"
        if column == COL_RANK:
            if row.mastery_kind == "none":
                return "–"
            if row.max_rank is None:
                return f"{row.highest_credited_rank} / ?"
            return f"{row.highest_credited_rank} / {row.max_rank}"
        if column == COL_MASTERED:
            return {None: "–", True: "Yes", False: "No"}[row.mastered]
        if column == COL_PRIORITY:
            return "" if row.priority is None else str(row.priority)
        return ""

    @staticmethod
    def _raw(row: database.CatalogOverviewRow, column: int):
        if column == COL_NAME:
            return row.name.casefold()
        if column == COL_CATEGORY:
            return row.category if row.category is not None else "\uffff"
        if column == COL_MASTERY:
            return row.earned_mastery
        if column == COL_RANK:
            return row.highest_credited_rank
        if column == COL_OWNED:
            return row.owned
        if column == COL_MASTERED:
            return {None: -1, True: 1, False: 0}[row.mastered]
        if column == COL_PRIORITY:
            return row.priority if row.priority is not None else -1
        return None


class CatalogFilterProxy(QSortFilterProxyModel):
    """Filter proxy supporting the Catalog page filters."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._search = ""
        self._category: str | None = None
        self._mastered: bool | None = None
        self._owned: bool | None = None
        self._ignored: bool | None = None

    def set_search(self, text: str) -> None:
        self._search = text.casefold()
        self._invalidate()

    def set_category(self, category: str | None) -> None:
        self._category = category
        self._invalidate()

    def set_mastered(self, mastered: bool | None) -> None:
        self._mastered = mastered
        self._invalidate()

    def set_owned(self, owned: bool | None) -> None:
        self._owned = owned
        self._invalidate()

    def set_ignored(self, ignored: bool | None) -> None:
        self._ignored = ignored
        self._invalidate()

    def _invalidate(self) -> None:
        # Re-run filterAcceptsRow and the sort without deprecated proxy API.
        self.beginResetModel()
        self.endResetModel()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if self._search:
            name = model.index(source_row, COL_NAME, source_parent).data(RAW_ROLE)
            if self._search not in name:
                return False
        if self._category is not None:
            category = model.index(source_row, COL_CATEGORY, source_parent).data(RAW_ROLE)
            if category != self._category:
                return False
        if self._mastered is not None:
            mastered = model.index(source_row, COL_MASTERED, source_parent).data(RAW_ROLE)
            if self._mastered and mastered != 1:
                return False
            if not self._mastered and mastered == 1:
                return False
        if self._owned is not None:
            owned = model.index(source_row, COL_OWNED, source_parent).data(RAW_ROLE)
            if owned != self._owned:
                return False
        if self._ignored is not None:
            ignored = model.index(source_row, COL_NAME, source_parent).data(
                IGNORED_ROLE
            )
            if ignored != self._ignored:
                return False
        return True


class CatalogPage(QWidget):
    """The Catalog page: filters on top, table below, Owned inline."""

    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._model = CatalogTableModel(connection)
        self._proxy = CatalogFilterProxy(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.setSortRole(RAW_ROLE)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Search…")
        self._category = QComboBox()
        self._mastered = QComboBox()
        self._owned = QComboBox()
        self._ignored = QComboBox()
        for combo, values, labels in (
            (self._category, None, None),
            (self._mastered, (True, False), ("Mastered", "Not mastered")),
            (self._owned, (True, False), ("Owned", "Not owned")),
        ):
            combo.addItem("All")
            if values:
                for value, label in zip(values, labels):
                    combo.addItem(label, value)
        # Ignored items are hidden from the normal view; the filter makes
        # the "hide from normal tracking" promise real and reversible.
        self._ignored.addItem("Not ignored", False)
        self._ignored.addItem("Ignored", True)
        self._ignored.addItem("All", None)

        self._view = QTableView()
        self._view.setModel(self._proxy)
        self._view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._view.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self._view.setSortingEnabled(True)
        self._view.setAlternatingRowColors(True)
        self._view.verticalHeader().setVisible(False)
        self._view.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self._view.horizontalHeader().setSectionResizeMode(
            COL_NAME, QHeaderView.ResizeMode.Stretch
        )
        self._view.sortByColumn(COL_NAME, Qt.SortOrder.AscendingOrder)
        self._view.doubleClicked.connect(self._open_item)

        self._set_owned_button = QPushButton("Set selected as owned")
        self._set_unowned_button = QPushButton("Set selected as not owned")
        self._selection_label = QLabel()
        self._set_owned_button.setEnabled(False)
        self._set_unowned_button.setEnabled(False)

        toolbar = QWidget()
        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._search, 1)
        layout.addWidget(QLabel("Category"))
        layout.addWidget(self._category)
        layout.addWidget(QLabel("Mastered"))
        layout.addWidget(self._mastered)
        layout.addWidget(QLabel("Owned"))
        layout.addWidget(self._owned)
        layout.addWidget(QLabel("Ignored"))
        layout.addWidget(self._ignored)

        actions = QWidget()
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.addWidget(self._set_owned_button)
        actions_layout.addWidget(self._set_unowned_button)
        actions_layout.addWidget(self._selection_label)
        actions_layout.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(toolbar)
        layout.addWidget(actions)
        layout.addWidget(self._view)

        self._search.textChanged.connect(self._proxy.set_search)
        self._category.currentIndexChanged.connect(self._category_changed)
        self._mastered.currentIndexChanged.connect(self._mastered_changed)
        self._owned.currentIndexChanged.connect(self._owned_changed)
        self._ignored.currentIndexChanged.connect(self._ignored_changed)
        self._model.modelReset.connect(self._reload_categories)
        self._reload_categories()
        self._ignored_changed()
        self._set_owned_button.clicked.connect(self._set_selected_owned)
        self._set_unowned_button.clicked.connect(self._set_selected_not_owned)
        self._view.selectionModel().selectionChanged.connect(
            self._selection_changed
        )
        # A reset (refresh, search, or filter change) clears the selection
        # without emitting selectionChanged, so the bulk actions have to
        # re-read the selection here or they would stay enabled with a
        # stale count while nothing is selected.
        self._proxy.modelReset.connect(self._selection_changed)
        self._selection_changed()

    def refresh(self) -> None:
        self._model.refresh()

    def visible_item_ids(self) -> list[str]:
        """Item ids currently visible after search and filters (test hook)."""
        ids: list[str] = []
        for row in range(self._proxy.rowCount()):
            proxy_index = self._proxy.index(row, COL_NAME)
            source_row = self._proxy.mapToSource(proxy_index).row()
            ids.append(self._model.overview_row(source_row).item_id)
        return ids

    def selected_item_ids(self) -> list[str]:
        """Canonical item ids for the selected rows, in catalog order (test hook)."""
        return [
            self._model.overview_row(row).item_id
            for row in self._selected_source_rows()
        ]

    def _selected_source_rows(self) -> list[int]:
        """Source-model rows behind the current selection, in catalog order."""
        selection = self._view.selectionModel()
        if selection is None:
            return []
        return sorted(
            self._proxy.mapToSource(index).row()
            for index in selection.selectedRows()
        )

    def _selection_changed(self) -> None:
        selected = len(self._selected_source_rows())
        self._selection_label.setText(
            "No selection" if selected == 0 else f"{selected} selected"
        )
        enabled = selected > 0
        self._set_owned_button.setEnabled(enabled)
        self._set_unowned_button.setEnabled(enabled)

    def _set_selected_owned(self) -> None:
        self._apply_owned(True)

    def _set_selected_not_owned(self) -> None:
        self._apply_owned(False)

    def _apply_owned(self, owned: bool) -> None:
        """Apply one ownership value to the selected rows atomically.

        A failed write is reported and the table is refreshed in both
        cases: the db operation rolls the whole selection back, so the
        refresh always shows committed state.
        """
        rows = [
            self._model.overview_row(row) for row in self._selected_source_rows()
        ]
        if not rows:
            return
        try:
            database.set_owned_for_items(self._connection, rows, owned)
        except (
            database.DatabaseError,
            database.ProgressValidationError,
            sqlite3.Error,
        ) as exc:
            QMessageBox.critical(
                self,
                "Ownership not changed",
                "The selected items were not changed.\n\n"
                f"{exc}",
            )
        self.refresh()

    def _reload_categories(self) -> None:
        previous = self._category.currentData()
        categories = self._model.categories()
        self._category.blockSignals(True)
        self._category.clear()
        self._category.addItem("All")
        for category in categories:
            self._category.addItem(category, category)
        if previous in categories:
            self._category.setCurrentIndex(self._category.findData(previous))
        else:
            self._category.setCurrentIndex(0)
        self._category.blockSignals(False)
        self._category_changed()

    def _category_changed(self) -> None:
        self._proxy.set_category(self._category.currentData())

    def _mastered_changed(self) -> None:
        self._proxy.set_mastered(self._mastered.currentData())

    def _owned_changed(self) -> None:
        self._proxy.set_owned(self._owned.currentData())

    def _ignored_changed(self) -> None:
        self._proxy.set_ignored(self._ignored.currentData())

    def _open_item(self, proxy_index) -> None:
        source_row = self._proxy.mapToSource(proxy_index).row()
        item_id = self._model.overview_row(source_row).item_id
        dialog = ItemDetailsDialog(self._connection, item_id, parent=self)
        if dialog.exec() == dialog.DialogCode.Accepted:
            self.refresh()
