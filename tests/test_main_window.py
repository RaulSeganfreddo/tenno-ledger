"""GUI tests for the main window shell."""

from PySide6.QtCore import QSettings

from tenno_ledger.ui.catalog import CatalogPage
from tenno_ledger.ui.dashboard import DashboardPage
from tenno_ledger.ui.main_window import MainWindow
from tenno_ledger.ui.settings import SettingsPage

from ui_helpers import install_sample_catalog, seed_progress


def make_window(qtbot, conn, tmp_path) -> MainWindow:
    install_sample_catalog(conn)
    seed_progress(conn)
    window = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(window)
    return window


def test_sidebar_navigation_switches_pages(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    assert window.windowTitle() == "Tenno Ledger"
    assert [window._navigation.item(i).text() for i in range(3)] == [
        "Dashboard",
        "Catalog",
        "Settings",
    ]
    assert isinstance(window._stack.currentWidget(), DashboardPage)
    window._navigation.setCurrentRow(1)
    assert isinstance(window._stack.currentWidget(), CatalogPage)
    window._navigation.setCurrentRow(2)
    assert isinstance(window._stack.currentWidget(), SettingsPage)


def test_status_bar_reports_catalog_counts(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    text = window._status_label.text()
    assert "4 tracked" in text
    assert "5 catalog items" in text
    assert "0 unresolved" in text
    assert "snapshot" in text


def test_menu_has_file_and_help_entries(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    menus = {action.text(): action.menu() for action in window.menuBar().actions()}
    file_actions = [a.text() for a in menus["&File"].actions()]
    assert "&Export personal state…" in file_actions
    assert "&Restore personal state…" in file_actions
    assert "&Quit" in file_actions
    help_actions = [a.text() for a in menus["&Help"].actions()]
    assert "&About" in help_actions


def test_window_geometry_is_persisted(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window.resize(700, 500)
    window.close()
    assert QSettings().value("main_window/geometry") is not None
    restored = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(restored)
    assert restored.width() == 700
    assert restored.height() == 500
