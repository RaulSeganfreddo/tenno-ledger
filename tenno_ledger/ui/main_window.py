"""Main window: sidebar navigation, pages, menus, and status bar."""

import sqlite3
from pathlib import Path

from PySide6.QtCore import QRectF, QSettings, QSize, Qt
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import config
from tenno_ledger import db as database
from tenno_ledger.groups import group_progress
from tenno_ledger.ui import settings as settings_actions
from tenno_ledger.ui import theme
from tenno_ledger.ui.catalog import CatalogPage
from tenno_ledger.ui.dashboard import DashboardPage
from tenno_ledger.ui.editing import ProgressEditor
from tenno_ledger.ui.images import ItemImages
from tenno_ledger.ui.profile_import import import_warframe_profile
from tenno_ledger.ui.settings import SettingsPage
from tenno_ledger.ui.star_chart import StarChartPage
from tenno_ledger.ui.widgets import UndoBar, literal, text_label

GEOMETRY_KEY = "main_window/geometry"
SIDEBAR_WIDTH = 226

DASHBOARD = "Dashboard"
CATALOG = "Catalog"
STAR_CHART = "Star Chart"
SETTINGS = "Settings"

# Navigation item data: which page to show, the catalog group if any, and
# the mastered count drawn at the right.
PAGE_ROLE = Qt.ItemDataRole.UserRole
GROUP_ROLE = Qt.ItemDataRole.UserRole + 1
COUNT_ROLE = Qt.ItemDataRole.UserRole + 2


class _NavigationDelegate(QStyledItemDelegate):
    """Draws a page or catalog group with its mastered count."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(0, 31 if index.data(GROUP_ROLE) else 37)

    def paint(self, painter: QPainter, option, index) -> None:
        colors = theme.tokens()
        flag = QStyle.StateFlag
        selected = bool(option.state & flag.State_Selected)
        is_group = bool(index.data(GROUP_ROLE))
        rect = QRectF(option.rect).adjusted(10, 1, -10, -1)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or option.state & flag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors.raised))
            painter.drawRoundedRect(rect, theme.RADIUS, theme.RADIUS)
        if theme.shows_focus(option.state):
            painter.setPen(QPen(QColor(colors.accent), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                rect.adjusted(1, 1, -1, -1), theme.RADIUS, theme.RADIUS
            )
        font = QFont(option.font)
        if selected or not is_group:
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(colors.muted if is_group and not selected else colors.text))
        middle = Qt.AlignmentFlag.AlignVCenter
        painter.drawText(
            rect.adjusted(24 if is_group else 12, 0, 0, 0),
            middle,
            index.data(Qt.ItemDataRole.DisplayRole),
        )
        count = index.data(COUNT_ROLE)
        if count:
            font.setWeight(QFont.Weight.Normal)
            font.setPointSizeF(max(6.0, font.pointSizeF() - 1))
            painter.setFont(font)
            painter.setPen(QColor(colors.muted))
            painter.drawText(
                rect.adjusted(0, 0, -10, 0),
                middle | Qt.AlignmentFlag.AlignRight,
                count,
            )
        painter.restore()


class MainWindow(QMainWindow):
    """The application shell with sidebar navigation and a status bar."""

    def __init__(
        self,
        connection,
        data_dir: Path,
        backups_dir: Path,
        parent=None,
    ):
        super().__init__(parent)
        self._connection = connection
        self._data_dir = Path(data_dir)
        self._backups_dir = Path(backups_dir)
        self._editor = ProgressEditor(connection, self)
        images = ItemImages()

        self.setWindowTitle(config.APP_DISPLAY_NAME)
        self.resize(1280, 800)

        self._dashboard = DashboardPage(connection, images)
        self._catalog = CatalogPage(connection, self._editor, images)
        self._star_chart = StarChartPage(connection, self._editor)
        self._settings = SettingsPage(connection, self._data_dir, self._backups_dir)
        self._stack = QStackedWidget()
        self._pages: dict[str, QWidget] = {
            DASHBOARD: self._dashboard,
            CATALOG: self._catalog,
            STAR_CHART: self._star_chart,
            SETTINGS: self._settings,
        }
        for page in self._pages.values():
            self._stack.addWidget(page)

        self._dashboard.group_activated.connect(self.open_group)
        self._dashboard.item_activated.connect(self.open_item)
        self._dashboard.import_requested.connect(self._import_profile)
        self._star_chart.import_requested.connect(self._import_profile)
        self._settings.progress_changed.connect(self._progress_replaced)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        layout.addWidget(self._stack, 1)
        self.setCentralWidget(central)

        self._undo_bar = UndoBar(central)
        self._undo_bar.undo_requested.connect(self.undo)
        self._editor.announced.connect(self._undo_bar.announce)
        self._editor.changed.connect(self._progress_edited)
        # The Star Chart page updates its own rows.
        self._editor.sources_changed.connect(self._sources_marked)
        self._catalog.notice.connect(self.show_warning)

        self._status_label = QLabel()
        self._status_label.setContentsMargins(0, 0, 12, 2)
        self.statusBar().addPermanentWidget(self._status_label)
        self.statusBar().setSizeGripEnabled(False)

        self._build_menus()
        self.refresh_status()
        self._navigation.setCurrentRow(0)
        self._restore_geometry()

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        sidebar.setAutoFillBackground(True)
        sidebar.setBackgroundRole(QPalette.ColorRole.Shadow)

        name = text_label(
            config.APP_DISPLAY_NAME, delta=2.5, weight=QFont.Weight.DemiBold
        )
        name.setForegroundRole(QPalette.ColorRole.Accent)
        name.setContentsMargins(22, 0, 0, 10)

        self._navigation = QListWidget()
        self._navigation.setFrameShape(QFrame.Shape.NoFrame)
        self._navigation.viewport().setAutoFillBackground(False)
        self._navigation.setItemDelegate(_NavigationDelegate(self._navigation))
        self._navigation.setMouseTracking(True)
        self._navigation.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._navigation.setAccessibleName("Pages")
        self._navigation.currentRowChanged.connect(self._navigate)

        import_button = QPushButton("Import profile…")
        import_button.clicked.connect(self._import_profile)
        footer = QHBoxLayout()
        footer.setContentsMargins(12, 0, 12, 0)
        footer.addWidget(import_button)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(0, 18, 0, 12)
        layout.setSpacing(2)
        layout.addWidget(name)
        layout.addWidget(self._navigation, 1)
        layout.addLayout(footer)
        return sidebar

    # --- Navigation --------------------------------------------------------

    def _navigate(self, row: int) -> None:
        item = self._navigation.item(row)
        if item is None:
            return
        page = item.data(PAGE_ROLE)
        if page == CATALOG:
            self._catalog.set_group(item.data(GROUP_ROLE), item.text())
        elif page == DASHBOARD:
            self._dashboard.refresh()
        elif page == STAR_CHART:
            self._star_chart.refresh()
        elif page == SETTINGS:
            self._settings.refresh()
        self._stack.setCurrentWidget(self._pages[page])

    def _select_page(self, page: str, group: str | None = None) -> None:
        for number in range(self._navigation.count()):
            item = self._navigation.item(number)
            if item.data(PAGE_ROLE) == page and item.data(GROUP_ROLE) == group:
                self._navigation.setCurrentRow(number)
                return

    def open_group(self, group: str) -> None:
        self._select_page(CATALOG, group)

    def open_item(self, item_id: str) -> None:
        """Show one item in the whole catalog."""
        self._select_page(CATALOG)
        self._catalog.reveal(item_id)

    def _update_navigation(self) -> None:
        """Fill the sidebar, keeping the current entry."""
        rows = database.catalog_overview(self._connection)
        navigation = self._navigation
        current = navigation.currentItem()
        key = (
            (current.data(PAGE_ROLE), current.data(GROUP_ROLE)) if current else None
        )
        # The open group stays listed after its last item was ignored, so
        # the page does not change under the user.
        groups = group_progress(rows, keep=key[1] if key else None)
        entries: list[tuple[str, str, str | None, str]] = [
            (DASHBOARD, DASHBOARD, None, ""),
            (
                CATALOG,
                CATALOG,
                None,
                f"{sum(p.mastered for p in groups)} / {sum(p.total for p in groups)}",
            ),
        ]
        entries += [
            (p.group.label, CATALOG, p.group.key, f"{p.mastered} / {p.total}")
            for p in groups
        ]
        entries.append((STAR_CHART, STAR_CHART, None, ""))
        entries.append((SETTINGS, SETTINGS, None, ""))

        shown = [
            (item.data(PAGE_ROLE), item.data(GROUP_ROLE))
            for item in (navigation.item(n) for n in range(navigation.count()))
        ]
        if shown != [(page, group) for _text, page, group, _count in entries]:
            navigation.blockSignals(True)
            navigation.clear()
            for text, page, group, _count in entries:
                item = QListWidgetItem(text)
                item.setData(PAGE_ROLE, page)
                item.setData(GROUP_ROLE, group)
                navigation.addItem(item)
            navigation.blockSignals(False)
            if key is not None:
                self._select_page(*key)
                if navigation.currentRow() < 0:
                    self._select_page(CATALOG)
        for number, (text, _page, _group, count) in enumerate(entries):
            item = navigation.item(number)
            item.setData(COUNT_ROLE, count)
            spoken = f"{text}, {count.replace('/', 'of')} mastered" if count else text
            item.setData(Qt.ItemDataRole.AccessibleTextRole, spoken)

    # --- Refreshing --------------------------------------------------------

    def refresh_all(self) -> None:
        """Refresh every page, the sidebar, and the status bar."""
        for page in self._pages.values():
            page.refresh()
        self.refresh_status()

    def refresh_status(self) -> None:
        totals = database.mastery_totals(self._connection)
        self._status_label.setText(
            f"{totals.tracked_items} tracked · {totals.catalog_items} "
            f"catalog items · {totals.unresolved_items} unresolved"
        )
        self._update_navigation()

    def _progress_edited(self, _item_ids: list[str]) -> None:
        """One edit was saved; the catalog page updates itself."""
        self.refresh_status()
        if self._stack.currentWidget() is self._dashboard:
            self._dashboard.refresh()

    def _sources_marked(self, _source_ids: list[str]) -> None:
        """A mark was saved or undone; items and their counts are unaffected."""
        if self._stack.currentWidget() is self._dashboard:
            self._dashboard.refresh()

    def _flush_pages(self) -> bool:
        """Save what is still being typed, before something else happens.

        Returns False when a typed mark could not be saved and was dropped.
        """
        self._catalog.flush()
        failure = self._star_chart.flush()
        if failure:
            self.show_warning(failure)
        return not failure

    def _progress_replaced(self) -> None:
        """An import or a restore rewrote progress, so undo starts over."""
        self._editor.clear()
        self._catalog.discard_unsaved()
        self.refresh_all()

    def undo(self) -> None:
        """Reverse the latest edit."""
        if not self._flush_pages():
            # The edit to take back is already gone; the one before it stays.
            return
        had_steps = self._undo_action.isEnabled()
        try:
            label = self._editor.undo()
        except sqlite3.Error as exc:
            self.show_warning(f"Not undone, and nothing was changed: {exc}")
            return
        if label is not None:
            self.statusBar().showMessage(f"Undone: {label}", 6000)
        elif had_steps:
            self.show_warning(
                "Not undone: this progress was changed again in the meantime."
            )
            self.refresh_all()

    def _history_changed(self, label: str) -> None:
        self._undo_action.setEnabled(bool(label))
        # The bar names one edit; its button must never undo another.
        self._undo_bar.hide()
        # "&" in an item name is not a menu shortcut.
        shown = label.replace("&", "&&")
        self._undo_action.setText(f"&Undo: {shown}" if shown else "&Undo")

    def show_warning(self, message: str) -> None:
        """Show a temporary status-bar warning."""
        self.statusBar().showMessage(message, 15000)

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        import_action = QAction("&Import Warframe profile…", self)
        import_action.triggered.connect(self._import_profile)
        file_menu.addAction(import_action)
        file_menu.addSeparator()
        export_action = QAction("&Export personal state…", self)
        export_action.triggered.connect(self._export)
        file_menu.addAction(export_action)
        restore_action = QAction("&Restore personal state…", self)
        restore_action.triggered.connect(self._restore)
        file_menu.addAction(restore_action)
        file_menu.addSeparator()
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)

        edit_menu = self.menuBar().addMenu("&Edit")
        self._undo_action = QAction("&Undo", self)
        self._undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self._undo_action.setEnabled(False)
        self._undo_action.triggered.connect(self.undo)
        edit_menu.addAction(self._undo_action)
        self._editor.history_changed.connect(self._history_changed)

        go_menu = self.menuBar().addMenu("&Go")
        for text, page, shortcut in (
            ("&Dashboard", DASHBOARD, "Ctrl+1"),
            ("&Catalog", CATALOG, "Ctrl+2"),
            ("S&tar Chart", STAR_CHART, "Ctrl+3"),
            ("&Settings", SETTINGS, "Ctrl+,"),
        ):
            action = QAction(text, self)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(
                lambda _checked=False, page=page: self._select_page(page)
            )
            go_menu.addAction(action)

        help_menu = self.menuBar().addMenu("&Help")
        about_action = QAction("&About", self)
        about_action.triggered.connect(self._about)
        help_menu.addAction(about_action)

    def _import_profile(self) -> None:
        self._flush_pages()
        if import_warframe_profile(self._connection, self._backups_dir, self):
            self._progress_replaced()

    def _export(self) -> None:
        self._flush_pages()
        settings_actions.export_personal_state(
            self._connection, self._data_dir, self
        )

    def _restore(self) -> None:
        self._flush_pages()
        if settings_actions.restore_personal_state(
            self._connection, self._backups_dir, self._data_dir, self
        ):
            self._progress_replaced()

    def _about(self) -> None:
        QMessageBox.about(
            self,
            f"About {config.APP_DISPLAY_NAME}",
            f"<b>{config.APP_DISPLAY_NAME}</b> {config.APP_VERSION}<br>"
            "An unofficial offline tracker for Mastery-bearing equipment "
            "in Warframe.<br><br>"
            "Personal progress stays on this machine. Not affiliated with "
            "or endorsed by Digital Extremes.",
        )

    def _restore_geometry(self) -> None:
        geometry = QSettings().value(GEOMETRY_KEY)
        if geometry is not None:
            self.restoreGeometry(geometry)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._undo_bar.place()

    def _close_anyway(self, unsaved: str) -> bool:
        answer = QMessageBox.question(
            self,
            "Change not saved",
            literal(f"{unsaved}\n\nClose anyway and lose this change?"),
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard

    def closeEvent(self, event) -> None:
        # Both pages save, even when the first one already failed.
        unsaved = self._catalog.flush()
        dropped = self._star_chart.flush()
        if dropped:
            # Unlike the catalog form, the page shows the stored mark again, so
            # there is nothing left to keep. The window stays open for another
            # try, and closing it once more works.
            QMessageBox.warning(self, "Mark not saved", literal(dropped))
            event.ignore()
            return
        if unsaved and not self._close_anyway(unsaved):
            event.ignore()
            return
        QSettings().setValue(GEOMETRY_KEY, self.saveGeometry())
        super().closeEvent(event)
