"""Main window: sidebar navigation, pages, menus, and status bar."""

from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QWidget,
)

from tenno_ledger import config
from tenno_ledger import db as database
from tenno_ledger.ui import settings as settings_actions
from tenno_ledger.ui.catalog import CatalogPage
from tenno_ledger.ui.dashboard import DashboardPage
from tenno_ledger.ui.profile_import import import_warframe_profile
from tenno_ledger.ui.settings import SettingsPage

PAGES = ("Dashboard", "Catalog", "Settings")
GEOMETRY_KEY = "main_window/geometry"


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

        self.setWindowTitle(config.APP_DISPLAY_NAME)
        self.resize(1080, 700)

        self._navigation = QListWidget()
        self._navigation.addItems(PAGES)
        self._navigation.setFixedWidth(170)
        self._navigation.currentRowChanged.connect(self._switch_page)

        self._stack = QStackedWidget()
        self._pages: dict[str, QWidget] = {}
        for page_name, page in (
            ("Dashboard", DashboardPage(connection)),
            ("Catalog", CatalogPage(connection)),
            (
                "Settings",
                SettingsPage(connection, self._data_dir, self._backups_dir),
            ),
        ):
            self._pages[page_name] = page
            self._stack.addWidget(page)
            if isinstance(page, SettingsPage):
                page.progress_changed.connect(self.refresh_all)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._navigation)
        layout.addWidget(self._stack, 1)
        self.setCentralWidget(central)

        self._status_label = QLabel()
        self.statusBar().addPermanentWidget(self._status_label)
        self.refresh_status()

        self._build_menus()
        self._restore_geometry()

    def refresh_all(self) -> None:
        """Refresh every page and the status bar."""
        for page in self._pages.values():
            page.refresh()
        self.refresh_status()

    def refresh_status(self) -> None:
        totals = database.mastery_totals(self._connection)
        snapshot = database.latest_snapshot(self._connection)
        snapshot_text = (
            "no snapshot"
            if snapshot is None
            else f"snapshot {snapshot['sha256'][:8]} from "
            f"{snapshot['generated_at']}"
        )
        self._status_label.setText(
            f"{totals.tracked_items} tracked · {totals.catalog_items} "
            f"catalog items · {totals.unresolved_items} unresolved · "
            f"{snapshot_text}"
        )

    def show_warning(self, message: str) -> None:
        """Show a temporary status-bar warning."""
        self.statusBar().showMessage(message, 15000)

    def _switch_page(self, row: int) -> None:
        self._stack.setCurrentIndex(row)
        page = self._stack.currentWidget()
        refresh = getattr(page, "refresh", None)
        if refresh is not None:
            refresh()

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

        help_menu = self.menuBar().addMenu("&Help")
        about_action = QAction("&About", self)
        about_action.triggered.connect(self._about)
        help_menu.addAction(about_action)

    def _import_profile(self) -> None:
        if import_warframe_profile(self._connection, self._backups_dir, self):
            self.refresh_all()

    def _export(self) -> None:
        settings_actions.export_personal_state(
            self._connection, self._data_dir, self
        )

    def _restore(self) -> None:
        if settings_actions.restore_personal_state(
            self._connection, self._backups_dir, self._data_dir, self
        ):
            self.refresh_all()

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

    def closeEvent(self, event) -> None:
        QSettings().setValue(GEOMETRY_KEY, self.saveGeometry())
        super().closeEvent(event)
