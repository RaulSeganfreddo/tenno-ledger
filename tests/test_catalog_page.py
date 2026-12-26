"""GUI tests for the Catalog page: filters, views, selection, and edits."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QItemSelectionModel, QSettings, Qt
from PySide6.QtGui import QFont

from tenno_ledger import db as database
from tenno_ledger.db import (
    get_catalog_overview,
    get_progress,
    overview_policy,
    upsert_progress,
)
from tenno_ledger.groups import ItemState
from tenno_ledger.models import UserItemProgress
from tenno_ledger.ui import catalog as catalog_module
from tenno_ledger.ui.catalog import (
    COL_CATEGORY,
    COL_MASTERY,
    COL_NAME,
    COL_OWNED,
    COL_STATUS,
    CatalogPage,
)

from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    add_unresolved,
    install_sample_catalog,
    seed_progress,
)

TRACKED = [ITEM_ALPHA, ITEM_BRAVO, ITEM_EPSILON, ITEM_GAMMA]


def make_page(qtbot, conn) -> CatalogPage:
    install_sample_catalog(conn)
    seed_progress(conn)
    page = CatalogPage(conn)
    qtbot.addWidget(page)
    return page


def visible(page: CatalogPage) -> list[str]:
    return page.visible_item_ids()


def cell(page: CatalogPage, item_id: str, column: int):
    return page._model.index(page._model.number_of(item_id), column)


def text(page: CatalogPage, item_id: str, column: int) -> str:
    return cell(page, item_id, column).data(Qt.ItemDataRole.DisplayRole)


def show(page: CatalogPage, key: str) -> None:
    page._show.setCurrentIndex(page._show.findData(key))


def sort_by(page: CatalogPage, key: str) -> None:
    page._sort.setCurrentIndex(page._sort.findData(key))


# --- Content and filters ----------------------------------------------------


def test_default_view_lists_tracked_items_sorted_by_name(qtbot, conn) -> None:
    """Items that give no Mastery stay out of the way until asked for."""
    page = make_page(qtbot, conn)
    assert visible(page) == TRACKED


def test_display_values(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    show(page, "all")
    assert text(page, ITEM_ALPHA, COL_STATUS) == "Mastered"
    assert text(page, ITEM_ALPHA, COL_MASTERY) == "3,000 / 3,000"
    assert text(page, ITEM_BRAVO, COL_CATEGORY) == "Warframes"
    assert text(page, ITEM_BRAVO, COL_STATUS) == "Rank 10 / 30"
    assert text(page, ITEM_BRAVO, COL_MASTERY) == "2,000 / 6,000"
    assert text(page, ITEM_GAMMA, COL_MASTERY) == "4,000 / 4,000"
    assert text(page, ITEM_DELTA, COL_STATUS) == "Not counted"
    assert text(page, ITEM_DELTA, COL_MASTERY) == "–"
    assert text(page, ITEM_EPSILON, COL_STATUS) == "Not started"
    spoken = cell(page, ITEM_BRAVO, COL_NAME).data(
        Qt.ItemDataRole.AccessibleTextRole
    )
    assert spoken == "Bravo, Rank 10 / 30"


def test_search_matches_every_word_in_any_order(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._search.setText("  ALP ")
    assert visible(page) == [ITEM_ALPHA]
    page._search.setText("ha al")
    assert visible(page) == [ITEM_ALPHA]
    page._search.setText("alpha bravo")
    assert visible(page) == []


def test_empty_result_offers_to_clear_the_filters(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._search.setText("nothing like this")
    page.set_state(ItemState.MASTERED)
    assert page._views.currentIndex() == 2
    page.clear_filters()
    assert visible(page) == TRACKED
    assert page._views.currentWidget() is page._grid


def test_group_filter_hides_the_repeated_category_column(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page.set_group("warframes", "Warframes")
    assert visible(page) == [ITEM_BRAVO]
    assert page._title.text() == "Warframes"
    assert page._table.isColumnHidden(COL_CATEGORY) is True
    page.set_group(None)
    assert visible(page) == TRACKED
    assert page._table.isColumnHidden(COL_CATEGORY) is False


def test_state_buttons_filter_and_count(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    labels = {state: b.text() for state, b in page._state_buttons.items()}
    assert labels == {
        None: "All  4",
        ItemState.NOT_STARTED: "Not started  1",
        ItemState.IN_PROGRESS: "In progress  1",
        ItemState.MASTERED: "Mastered  2",
    }
    page._state_buttons[ItemState.MASTERED].click()
    assert visible(page) == [ITEM_ALPHA, ITEM_GAMMA]
    page._state_buttons[ItemState.IN_PROGRESS].click()
    assert visible(page) == [ITEM_BRAVO]
    # The counts describe the other filters, not the chosen state.
    assert page._state_buttons[None].text() == "All  4"


def test_show_filter_reaches_every_kind_of_row(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    add_unresolved(conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    database.set_ignored_for_items(conn, [epsilon], True)
    page.refresh()
    expected = {
        "tracked": [ITEM_ALPHA, ITEM_BRAVO, ITEM_GAMMA],
        "owned": [ITEM_ALPHA, ITEM_GAMMA, GHOST],
        "not_owned": [ITEM_BRAVO],
        "ignored": [ITEM_EPSILON],
        "uncounted": [ITEM_DELTA],
        "missing": [GHOST],
    }
    for key, items in expected.items():
        show(page, key)
        assert sorted(visible(page)) == sorted(items), key
    show(page, "all")
    assert len(visible(page)) == 6


def test_unresolved_items_are_marked(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    add_unresolved(conn)
    page.refresh()
    show(page, "missing")
    index = cell(page, GHOST, COL_NAME)
    assert index.data(Qt.ItemDataRole.DisplayRole) == "Ghost (not in catalog)"
    font = index.data(Qt.ItemDataRole.FontRole)
    assert isinstance(font, QFont) and font.italic()


def test_sorting_by_what_is_left_puts_finished_items_last(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    sort_by(page, "closest")
    assert visible(page) == [ITEM_BRAVO, ITEM_EPSILON, ITEM_ALPHA, ITEM_GAMMA]


def test_column_sort_lasts_until_another_sort_is_chosen(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    header = page._table.horizontalHeader()
    header.setSortIndicator(COL_NAME, Qt.SortOrder.DescendingOrder)
    assert visible(page) == TRACKED[::-1]
    page._search.setText("a")
    assert visible(page) == [ITEM_GAMMA, ITEM_BRAVO, ITEM_ALPHA]
    page._search.clear()
    sort_by(page, "closest")
    assert header.sortIndicatorSection() == -1
    assert visible(page) == [ITEM_BRAVO, ITEM_EPSILON, ITEM_ALPHA, ITEM_GAMMA]


def test_view_and_sort_are_remembered(qtbot, conn, qt_config_env) -> None:
    page = make_page(qtbot, conn)
    page.set_view("list")
    sort_by(page, "closest")
    assert QSettings().value("catalog/view") == "list"
    again = CatalogPage(conn)
    qtbot.addWidget(again)
    assert again._views.currentWidget() is again._table
    assert again._sort.currentData() == "closest"


# --- Selection --------------------------------------------------------------


@pytest.mark.parametrize("view", ["grid", "list"])
def test_selection_drives_the_panel_in_both_views(qtbot, conn, view) -> None:
    page = make_page(qtbot, conn)
    page.set_view(view)
    assert page._panel._pages.currentIndex() == 0
    page._view.selectionModel().select(
        cell(page, ITEM_BRAVO, COL_NAME),
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows,
    )
    assert page.selected_item_ids() == [ITEM_BRAVO]
    assert page._panel._pages.currentIndex() == 1
    assert page._panel._title.text() == "Bravo"
    page.select_items([ITEM_ALPHA, ITEM_BRAVO])
    assert page._panel._pages.currentIndex() == 2
    assert page._panel._selection_title.text() == "2 items selected"


def test_selection_survives_what_keeps_the_item_visible(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page.select_items([ITEM_ALPHA, ITEM_BRAVO])
    page.set_view("list")
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_BRAVO]
    page.refresh()
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_BRAVO]
    header = page._table.horizontalHeader()
    header.setSortIndicator(COL_MASTERY, Qt.SortOrder.DescendingOrder)
    assert visible(page) == [ITEM_GAMMA, ITEM_ALPHA, ITEM_BRAVO, ITEM_EPSILON]
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_BRAVO]
    page._search.setText("alpha")
    assert page.selected_item_ids() == [ITEM_ALPHA]
    # A hidden item must never stay a target for an edit.
    page._search.setText("gamma")
    assert page.selected_item_ids() == []
    assert page._panel._pages.currentIndex() == 0
    assert page._actions["mastered"].isEnabled() is False


def test_restoring_a_selection_updates_the_panel_once(
    qtbot, conn, monkeypatch
) -> None:
    """One update per item made large selections take seconds."""
    page = make_page(qtbot, conn)
    calls = []
    show_rows = page._panel.show_rows
    monkeypatch.setattr(
        page._panel, "show_rows", lambda rows: (calls.append(rows), show_rows(rows))
    )
    page.select_items([ITEM_ALPHA, ITEM_GAMMA, ITEM_EPSILON])
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_EPSILON, ITEM_GAMMA]
    assert len(calls) == 1
    page.select_items([])
    assert page.selected_item_ids() == []


def test_enter_in_the_search_selects_the_first_result(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._search.setText("bra")
    qtbot.keyClick(page._search, Qt.Key.Key_Return)
    assert page.selected_item_ids() == [ITEM_BRAVO]


def test_reveal_drops_the_filters_that_hide_an_item(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._search.setText("alpha")
    page.reveal(ITEM_BRAVO)
    assert page.selected_item_ids() == [ITEM_BRAVO]
    page.reveal(ITEM_DELTA)  # not counted, so not in the default filter
    assert page.selected_item_ids() == [ITEM_DELTA]
    page.reveal("de:/unknown")
    assert page.selected_item_ids() == [ITEM_DELTA]


# --- Edits ------------------------------------------------------------------


def test_toggle_owned_in_the_list(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    for item_id in (ITEM_BRAVO, ITEM_EPSILON):
        assert page._model.setData(
            cell(page, item_id, COL_OWNED),
            Qt.CheckState.Checked,
            Qt.ItemDataRole.CheckStateRole,
        )
        assert get_progress(conn, item_id).owned is True
        state = cell(page, item_id, COL_OWNED).data(Qt.ItemDataRole.CheckStateRole)
        assert state == Qt.CheckState.Checked
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10
    assert get_progress(conn, ITEM_EPSILON).highest_credited_rank == 0


def test_mark_selection_mastered_and_undo(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    before = database.list_progress(conn)
    page.select_items([ITEM_ALPHA, ITEM_BRAVO, ITEM_EPSILON])
    page._panel._bulk_master.click()

    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 30
    epsilon = get_progress(conn, ITEM_EPSILON)
    assert (epsilon.highest_credited_rank, epsilon.gilded) == (30, True)
    assert page._state_buttons[ItemState.MASTERED].text() == "Mastered  4"
    # The selection stays, and there is nothing left to master in it.
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_BRAVO, ITEM_EPSILON]
    assert page._panel._bulk_master.isEnabled() is False

    # Alpha was mastered already, so the label counts only real changes.
    assert page._editor.undo() == "2 items marked as mastered"
    assert database.list_progress(conn) == before
    assert text(page, ITEM_BRAVO, COL_STATUS) == "Rank 10 / 30"


def test_edited_items_keep_their_place_until_the_filter_changes(
    qtbot, conn
) -> None:
    """The item being edited must not jump away under the pointer."""
    page = make_page(qtbot, conn)
    page.set_state(ItemState.IN_PROGRESS)
    page.select_items([ITEM_BRAVO])
    page.mark_selected_mastered()
    assert visible(page) == [ITEM_BRAVO]
    assert page.selected_item_ids() == [ITEM_BRAVO]
    assert text(page, ITEM_BRAVO, COL_STATUS) == "Mastered"
    page.set_state(ItemState.NOT_STARTED)
    page.set_state(ItemState.IN_PROGRESS)
    assert visible(page) == []


def test_ignoring_hides_items_and_undo_brings_them_back(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page.select_items([ITEM_ALPHA, ITEM_BRAVO])
    page._panel.bulk_buttons["ignore"].click()
    assert visible(page) == [ITEM_EPSILON, ITEM_GAMMA]
    assert page.selected_item_ids() == []
    assert get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30
    page._editor.undo()
    assert visible(page) == TRACKED

    page.select_items([ITEM_ALPHA])
    page.set_selected_ignored(True)
    show(page, "ignored")
    page.select_items([ITEM_ALPHA])
    page.set_selected_ignored(False)
    assert visible(page) == []
    assert get_progress(conn, ITEM_ALPHA).ignored is False


def test_bulk_owned_resolves_selection_through_sort_and_filter(
    qtbot, conn
) -> None:
    page = make_page(qtbot, conn)
    sort_by(page, "closest")
    page._search.setText("gam")
    assert visible(page) == [ITEM_GAMMA]
    page.select_items([ITEM_GAMMA])
    before = get_progress(conn, ITEM_GAMMA)
    page.set_selected_owned(False)
    after = get_progress(conn, ITEM_GAMMA)
    assert after == replace(before, owned=False, updated_at=after.updated_at)
    assert get_progress(conn, ITEM_ALPHA).owned is True
    assert get_progress(conn, ITEM_EPSILON) is None


def test_bulk_owned_preserves_every_other_field(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON,
            highest_credited_rank=12,
            owned=True,
            crafted=True,
            gilded=True,
            forma_count=3,
            priority=2,
            ignored=True,
            notes="leave me alone",
        ),
        policy=overview_policy(epsilon),
    )
    page.refresh()
    assert ITEM_EPSILON not in visible(page)
    show(page, "all")
    before = get_progress(conn, ITEM_EPSILON)
    page.select_items([ITEM_EPSILON, ITEM_BRAVO])
    page._panel.bulk_buttons["not_owned"].click()
    after = get_progress(conn, ITEM_EPSILON)
    assert after == replace(before, owned=False, updated_at=after.updated_at)


def test_a_real_database_failure_is_reported(qtbot, conn, monkeypatch) -> None:
    """A failing write must be reported, never silently dropped."""
    page = make_page(qtbot, conn)
    before = database.list_progress(conn)
    reported: list[tuple] = []
    monkeypatch.setattr(
        catalog_module.QMessageBox, "critical", lambda *args: reported.append(args)
    )
    # A real sqlite3.IntegrityError, not a mocked exception type.
    conn.execute(
        "CREATE TRIGGER block_progress_update BEFORE UPDATE ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked by test trigger'); END"
    )
    page.select_items([ITEM_BRAVO, ITEM_EPSILON])
    page.set_selected_owned(True)

    assert len(reported) == 1
    assert reported[0][1] == "Nothing was changed"
    assert "blocked by test trigger" in reported[0][2]
    assert database.list_progress(conn) == before
    assert page._editor.undo() is None
    state = cell(page, ITEM_BRAVO, COL_OWNED).data(Qt.ItemDataRole.CheckStateRole)
    assert state == Qt.CheckState.Unchecked


def test_cards_paint_without_an_image_pack(qtbot, conn, tmp_path) -> None:
    from tenno_ledger.ui.images import ItemImages

    install_sample_catalog(conn)
    page = CatalogPage(conn, images=ItemImages(tmp_path / "missing"))
    qtbot.addWidget(page)
    page.resize(900, 600)
    page.show()
    page.select_items([ITEM_ALPHA])
    assert page.grab().isNull() is False
