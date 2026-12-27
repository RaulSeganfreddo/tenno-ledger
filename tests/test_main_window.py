"""GUI tests for the main window shell."""

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QMessageBox, QPushButton

from tenno_ledger.db import get_progress
from tenno_ledger.services.backup import export_progress, restore_progress
from tenno_ledger.ui.catalog import CatalogPage
from tenno_ledger.ui.dashboard import DashboardPage
from tenno_ledger.ui.main_window import COUNT_ROLE, MainWindow
from tenno_ledger.ui.settings import SettingsPage
from tenno_ledger.ui.star_chart import StarChartPage

from source_helpers import (
    NODE,
    PILOTING,
    install_source_catalog,
    record_import,
    stored_values,
)
from ui_helpers import (
    ITEM_BRAVO,
    ITEM_EPSILON,
    install_sample_catalog,
    seed_progress,
)


def navigation_names(window) -> list[str]:
    return [
        window._navigation.item(row).text()
        for row in range(window._navigation.count())
    ]


def make_window(qtbot, conn, tmp_path) -> MainWindow:
    install_sample_catalog(conn)
    seed_progress(conn)
    window = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(window)
    return window


def test_sidebar_navigation_switches_pages(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    assert window.windowTitle() == "Tenno Ledger"
    assert navigation_names(window) == [
        "Dashboard",
        "Catalog",
        "Warframes",
        "Modular",
        "Other",
        "Star Chart",
        "Settings",
    ]
    assert isinstance(window._stack.currentWidget(), DashboardPage)
    window._navigation.setCurrentRow(1)
    assert isinstance(window._stack.currentWidget(), CatalogPage)
    assert len(window._catalog.visible_item_ids()) == 4
    window._navigation.setCurrentRow(2)
    assert isinstance(window._stack.currentWidget(), CatalogPage)
    assert window._catalog.visible_item_ids() == [ITEM_BRAVO]
    window._navigation.setCurrentRow(5)
    assert isinstance(window._stack.currentWidget(), StarChartPage)
    window._navigation.setCurrentRow(6)
    assert isinstance(window._stack.currentWidget(), SettingsPage)


def test_sidebar_counts_follow_edits_and_undo(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)

    def warframes() -> str:
        return window._navigation.item(2).data(COUNT_ROLE)

    assert warframes() == "0 / 1"
    window.open_item(ITEM_BRAVO)
    window._catalog.mark_selected_mastered()
    assert warframes() == "1 / 1"
    assert window._undo_bar.text() == "Bravo marked as mastered"
    assert window._undo_bar.isHidden() is False
    assert window._undo_action.text() == "&Undo: Bravo marked as mastered"

    window._undo_action.trigger()
    assert warframes() == "0 / 1"
    assert window._undo_bar.isHidden() is True
    assert window._undo_action.isEnabled() is False
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10


def test_dashboard_links_open_the_catalog(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    rows = {row.text(): row for row in window._dashboard._group_rows}
    rows["Warframes"].click()
    assert window._stack.currentWidget() is window._catalog
    assert window._catalog.visible_item_ids() == [ITEM_BRAVO]

    window._navigation.setCurrentRow(0)
    window._dashboard._closest_rows[0].click()
    assert window._stack.currentWidget() is window._catalog
    assert window._catalog.selected_item_ids() == [ITEM_BRAVO]


def test_replaced_progress_cannot_be_undone_over(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    """An import or a restore must not be reverted by an older undo step."""
    window = make_window(qtbot, conn, tmp_path)
    window.open_item(ITEM_BRAVO)
    window._catalog.mark_selected_mastered()
    window._settings.progress_changed.emit()
    assert window._undo_action.isEnabled() is False
    window.undo()
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 30


def test_window_fits_a_small_laptop_screen(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window._navigation.setCurrentRow(1)
    window.show()
    assert window.minimumSizeHint().width() <= 1100
    assert window.minimumSizeHint().height() <= 640


def test_status_bar_reports_catalog_counts(qtbot, conn, tmp_path, qt_config_env) -> None:
    window = make_window(qtbot, conn, tmp_path)
    text = window._status_label.text()
    assert "4 tracked" in text
    assert "5 catalog items" in text
    assert "0 unresolved" in text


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


def show_active(qtbot, window) -> None:
    """Shortcuts only reach an active window."""
    with qtbot.waitActive(window):
        window.show()
        window.activateWindow()


def test_ctrl_z_undoes_a_number_right_after_changing_it(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    show_active(qtbot, window)
    window.open_item(ITEM_BRAVO)
    for field, column in (
        (window._catalog._panel._rank, "highest_credited_rank"),
        (window._catalog._panel._forma, "forma_count"),
        (window._catalog._panel._priority, "priority"),
    ):
        before = getattr(get_progress(conn, ITEM_BRAVO), column)
        field.setFocus()
        qtbot.keyClick(field, Qt.Key.Key_Up)
        assert getattr(get_progress(conn, ITEM_BRAVO), column) == (before or 0) + 1
        qtbot.keyClick(field, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert getattr(get_progress(conn, ITEM_BRAVO), column) == before


def test_ctrl_z_while_typing_a_number_only_takes_back_the_text(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    """It must not reach past the typed number and undo an earlier edit."""
    window = make_window(qtbot, conn, tmp_path)
    show_active(qtbot, window)
    window.open_item(ITEM_EPSILON)
    panel = window._catalog._panel
    panel._owned.click()
    panel._rank.setFocus()
    panel._rank.selectAll()
    qtbot.keyClicks(panel._rank, "5")  # refused, if it were saved
    qtbot.keyClick(panel._rank, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert get_progress(conn, ITEM_EPSILON).owned is True
    assert panel._rank.value() == 0
    # With nothing half typed, the same keys undo the last edit.
    panel._rank.interpretText()
    assert panel._rank._is_typing() is False
    qtbot.keyClick(panel._rank, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert get_progress(conn, ITEM_EPSILON) is None


def test_undo_reports_a_database_failure(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window.open_item(ITEM_BRAVO)
    window._catalog.mark_selected_mastered()
    conn.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    window.undo()
    assert "Not undone" in window.statusBar().currentMessage()
    assert window._undo_action.isEnabled() is True
    conn.execute("DROP TRIGGER block")
    window.undo()
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10


def test_undo_menu_shows_an_ampersand_in_a_name(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window._history_changed("Silva & Aegis edited")
    assert window._undo_action.text() == "&Undo: Silva && Aegis edited"


def test_ignoring_the_last_item_of_a_group_stays_in_the_group(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window.open_group("warframes")
    window._catalog.select_items([ITEM_BRAVO])
    window._catalog.set_selected_ignored(True)
    assert window._navigation.currentItem().text() == "Warframes"
    assert window._navigation.currentItem().data(COUNT_ROLE) == "0 / 0"
    assert window._catalog._title.text() == "Warframes"
    window.undo()
    assert window._catalog.visible_item_ids() == [ITEM_BRAVO]


def test_the_undo_bar_never_undoes_another_edit(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = make_window(qtbot, conn, tmp_path)
    window._navigation.setCurrentRow(1)
    window._catalog.select_items([ITEM_BRAVO, ITEM_EPSILON])
    window._catalog.mark_selected_mastered()
    assert window._undo_bar.isHidden() is False
    window.open_item(ITEM_BRAVO)
    assert window._undo_bar.isHidden() is False
    window._catalog._panel._crafted.click()
    # The bar named the bulk edit, which is no longer the latest one.
    assert window._undo_bar.isHidden() is True
    window.undo()
    assert get_progress(conn, ITEM_BRAVO).crafted is False
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 30


def block_updates(conn) -> None:
    conn.execute(
        "CREATE TRIGGER block BEFORE UPDATE ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )


def test_a_failed_edit_never_overwrites_restored_progress(
    qtbot, conn, tmp_path, qt_config_env, monkeypatch
) -> None:
    reported: list[tuple] = []
    monkeypatch.setattr(
        QMessageBox, "critical", staticmethod(lambda *args: reported.append(args))
    )
    window = make_window(qtbot, conn, tmp_path)
    window.open_item(ITEM_BRAVO)
    export = export_progress(conn)
    block_updates(conn)
    window._catalog._panel._rank.setValue(25)
    window._navigation.setCurrentRow(window._navigation.count() - 1)
    conn.execute("DROP TRIGGER block")
    restore_progress(conn, export, tmp_path / "backups")
    window._settings.progress_changed.emit()
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10
    assert window._catalog._panel._rank.value() == 10
    assert window._undo_action.isEnabled() is False
    qtbot.waitUntil(lambda: len(reported) == 1)
    assert "Bravo" in reported[0][2]


def test_closing_asks_before_losing_a_failed_edit(
    qtbot, conn, tmp_path, qt_config_env, monkeypatch
) -> None:
    asked: list[str] = []
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Discard]

    def question(_parent, _title, text, *_args):
        asked.append(text)
        return answers.pop(0)

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    window = make_window(qtbot, conn, tmp_path)
    window.show()
    window.open_item(ITEM_BRAVO)
    block_updates(conn)
    window._catalog._panel._notes.setPlainText("do not lose me")
    assert window.close() is False
    assert window.isVisible() is True
    assert "do not lose me" in asked[0]
    assert window.close() is True
    assert len(asked) == 2


def marked_window(qtbot, conn, tmp_path) -> MainWindow:
    """An imported profile without any mission, shown on the Star Chart."""
    install_source_catalog(conn)
    seed_progress(conn)
    record_import(conn)
    window = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(window)
    window._select_page("Star Chart")
    window._star_chart._tree.expandAll()
    return window


def gaia_of(window):
    return window._star_chart._items[NODE]


def test_a_mark_and_its_undo_reach_the_open_pages(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = marked_window(qtbot, conn, tmp_path)
    gaia = gaia_of(window)
    gaia.setCheckState(3, Qt.CheckState.Checked)
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}
    assert window._undo_bar.text() == "Marked Gaia as completed"
    assert window._undo_action.text() == "&Undo: Marked Gaia as completed"
    window.undo()
    assert stored_values(conn) == {}
    assert gaia_of(window) is gaia  # updated in place, on the open page
    assert gaia.checkState(3) == Qt.CheckState.Unchecked
    assert gaia.text(3) == "Not completed"
    assert window.statusBar().currentMessage() == "Undone: Marked Gaia as completed"

    gaia.setCheckState(3, Qt.CheckState.Checked)
    window._select_page("Dashboard")
    assert "rests only on your marks" in window._dashboard._note.text()
    window.undo()  # from the Dashboard
    assert "rests only on your marks" not in window._dashboard._note.text()


def test_undo_reverses_marks_and_equipment_in_order(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = marked_window(qtbot, conn, tmp_path)
    gaia_of(window).setCheckState(3, Qt.CheckState.Checked)
    window.open_item(ITEM_BRAVO)
    window._catalog.mark_selected_mastered()
    window.undo()
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}
    window.undo()
    assert stored_values(conn) == {}


@pytest.mark.parametrize("through", ["import", "restore"])
def test_an_import_or_a_restore_clears_the_mark_history(
    qtbot, conn, tmp_path, qt_config_env, through: str
) -> None:
    window = marked_window(qtbot, conn, tmp_path)
    export = export_progress(conn)
    gaia_of(window).setCheckState(3, Qt.CheckState.Checked)
    if through == "restore":
        restore_progress(conn, export, tmp_path / "backups")
    window._settings.progress_changed.emit()
    assert window._undo_action.isEnabled() is False
    expected = Qt.CheckState.Checked if through == "import" else Qt.CheckState.Unchecked
    assert gaia_of(window).checkState(3) == expected


def test_undo_stops_when_a_typed_rank_cannot_be_saved(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    window = marked_window(qtbot, conn, tmp_path)
    window.show()
    gaia_of(window).setCheckState(3, Qt.CheckState.Checked)
    field = window._star_chart._fields[PILOTING]
    field.setFocus()
    field.selectAll()
    qtbot.keyClicks(field, "7")
    conn.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_source_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    window.undo()
    assert "blocked" in window.statusBar().currentMessage()
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}
    assert field.value() == 0
    conn.execute("DROP TRIGGER block")
    window.undo()
    assert stored_values(conn) == {}


def test_a_fast_click_on_undo_stops_when_a_rank_cannot_be_saved(
    qtbot, conn, tmp_path, qt_config_env, monkeypatch
) -> None:
    dialogs: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _parent, _title, text: dialogs.append(text)),
    )
    window = marked_window(qtbot, conn, tmp_path)
    show_active(qtbot, window)
    gaia_of(window).setCheckState(3, Qt.CheckState.Checked)
    field = window._star_chart._fields[PILOTING]
    field.setFocus()
    field.selectAll()
    qtbot.keyClicks(field, "7")
    conn.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_source_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    undo = next(
        button
        for button in window._undo_bar.findChildren(QPushButton)
        if button.text() == "Undo"
    )
    # The press takes the focus from the field, which saves the number.
    qtbot.mouseClick(undo, Qt.MouseButton.LeftButton)
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}
    assert "blocked" in window.statusBar().currentMessage()
    qtbot.wait(10)
    assert dialogs == []  # reported once
    window.undo()
    conn.execute("DROP TRIGGER block")
    assert stored_values(conn) == {}


@pytest.mark.parametrize("retry", [True, False])
def test_closing_saves_a_rank_still_being_typed(
    qtbot, conn, tmp_path, qt_config_env, monkeypatch, retry
) -> None:
    warned: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, text: warned.append(text)),
    )
    # The mark is already dropped, so nothing may offer to keep it.
    monkeypatch.setattr(QMessageBox, "question", staticmethod(pytest.fail))
    window = marked_window(qtbot, conn, tmp_path)
    window.show()
    field = window._star_chart._fields[PILOTING]
    field.setFocus()
    field.selectAll()
    conn.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_source_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    qtbot.keyClicks(field, "7")
    assert window.close() is False
    assert "The mark was not saved" in warned[0] and "blocked" in warned[0]
    assert field.value() == 0
    if retry:
        conn.execute("DROP TRIGGER block")
        field.selectAll()
        qtbot.keyClicks(field, "7")
    assert window.close() is True  # a failing database never traps the window
    assert len(warned) == 1
    assert stored_values(conn) == ({PILOTING: (0, 0, 7, 0)} if retry else {})
