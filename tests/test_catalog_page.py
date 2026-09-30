"""GUI tests for the Catalog page: model, filters, inline Owned toggle."""

from dataclasses import replace

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QTableView

from tenno_ledger import db as database
from tenno_ledger.db import (
    get_catalog_overview,
    get_progress,
    overview_policy,
    upsert_progress,
)
from tenno_ledger.models import UserItemProgress
from tenno_ledger.ui import catalog as catalog_module
from tenno_ledger.ui.catalog import (
    COL_MASTERED,
    COL_MASTERY,
    COL_NAME,
    COL_OWNED,
    COL_RANK,
    CatalogPage,
)

from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    POLICY_RANK40,
    add_unresolved,
    install_sample_catalog,
    seed_progress,
)

ALL_ITEMS = (
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
)
def make_page(qtbot, conn) -> CatalogPage:
    install_sample_catalog(conn)
    seed_progress(conn)
    page = CatalogPage(conn)
    qtbot.addWidget(page)
    return page


def visible(page: CatalogPage) -> list[str]:
    return page.visible_item_ids()


def proxy_index(page: CatalogPage, item_id: str, column: int):
    ids = visible(page)
    assert item_id in ids
    return page._proxy.index(ids.index(item_id), column)


def select_rows(page: CatalogPage, item_ids: list[str]) -> None:
    selection = page._view.selectionModel()
    for item_id in item_ids:
        selection.select(
            proxy_index(page, item_id, COL_NAME),
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )


def test_default_view_lists_all_items_sorted_by_name(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert visible(page) == list(ALL_ITEMS)


def test_display_values(qtbot, conn) -> None:
    page = make_page(qtbot, conn)

    def cell(item_id: str, column: int) -> str:
        return proxy_index(page, item_id, column).data(Qt.ItemDataRole.DisplayRole)

    assert cell(ITEM_ALPHA, COL_NAME) == "Alpha"
    assert cell(ITEM_ALPHA, COL_MASTERY) == "3,000 / 3,000"
    assert cell(ITEM_ALPHA, COL_RANK) == "30 / 30"
    assert cell(ITEM_ALPHA, COL_MASTERED) == "Yes"
    assert cell(ITEM_BRAVO, COL_MASTERY) == "2,000 / 6,000"
    assert cell(ITEM_BRAVO, COL_MASTERED) == "No"
    assert cell(ITEM_GAMMA, COL_RANK) == "40 / 40"
    assert cell(ITEM_DELTA, COL_MASTERY) == "–"
    assert cell(ITEM_DELTA, COL_RANK) == "–"
    assert cell(ITEM_DELTA, COL_MASTERED) == "–"
    alpha_owned = proxy_index(page, ITEM_ALPHA, COL_OWNED).data(
        Qt.ItemDataRole.CheckStateRole
    )
    assert alpha_owned == Qt.CheckState.Checked
    bravo_owned = proxy_index(page, ITEM_BRAVO, COL_OWNED).data(
        Qt.ItemDataRole.CheckStateRole
    )
    assert bravo_owned == Qt.CheckState.Unchecked


def test_search_filters_by_name(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._search.setText("alp")
    assert visible(page) == [ITEM_ALPHA]
    page._search.setText("ma")
    assert visible(page) == [ITEM_GAMMA]
    page._search.setText("")
    assert len(visible(page)) == 5


def test_category_filter(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    page._category.setCurrentIndex(page._category.findText("warframe"))
    assert visible(page) == [ITEM_BRAVO]
    page._category.setCurrentIndex(page._category.findText("primary"))
    assert visible(page) == [ITEM_ALPHA]
    page._category.setCurrentIndex(0)  # All
    assert len(visible(page)) == 5


def test_mastered_filter(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    mastered_combo = page._mastered
    mastered_combo.setCurrentIndex(mastered_combo.findText("Mastered"))
    assert visible(page) == [ITEM_ALPHA, ITEM_GAMMA]
    mastered_combo.setCurrentIndex(mastered_combo.findText("Not mastered"))
    # Not mastered also includes Delta, which has no meaningful state.
    assert visible(page) == [ITEM_BRAVO, ITEM_DELTA, ITEM_EPSILON]


def test_owned_filter(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    owned_combo = page._owned
    owned_combo.setCurrentIndex(owned_combo.findText("Owned"))
    assert visible(page) == [ITEM_ALPHA, ITEM_GAMMA]
    owned_combo.setCurrentIndex(owned_combo.findText("Not owned"))
    assert visible(page) == [ITEM_BRAVO, ITEM_DELTA, ITEM_EPSILON]


def test_ignored_items_are_hidden_and_filterable(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert visible(page) == list(ALL_ITEMS)

    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_EPSILON, ignored=True),
        policy=overview_policy(epsilon),
    )
    page.refresh()
    # "hide from normal tracking" is the default view.
    assert visible(page) == [ITEM_ALPHA, ITEM_BRAVO, ITEM_DELTA, ITEM_GAMMA]

    ignored_combo = page._ignored
    ignored_combo.setCurrentIndex(ignored_combo.findText("Ignored"))
    assert visible(page) == [ITEM_EPSILON]

    ignored_combo.setCurrentIndex(ignored_combo.findText("All"))
    assert visible(page) == list(ALL_ITEMS)


def test_toggle_owned_updates_existing_row(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert get_progress(conn, ITEM_BRAVO).owned is False
    index = proxy_index(page, ITEM_BRAVO, COL_OWNED)
    assert page._proxy.setData(
        index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole
    )
    assert get_progress(conn, ITEM_BRAVO).owned is True
    state = proxy_index(page, ITEM_BRAVO, COL_OWNED).data(
        Qt.ItemDataRole.CheckStateRole
    )
    assert state == Qt.CheckState.Checked


def test_toggle_owned_creates_progress_row_when_missing(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert get_progress(conn, ITEM_DELTA) is None
    index = proxy_index(page, ITEM_DELTA, COL_OWNED)
    assert page._proxy.setData(
        index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole
    )
    progress = get_progress(conn, ITEM_DELTA)
    assert progress is not None
    assert progress.owned is True
    assert progress.highest_credited_rank == 0


def test_unresolved_items_are_marked(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    add_unresolved(conn)
    page.refresh()
    assert GHOST in visible(page)
    index = proxy_index(page, GHOST, COL_NAME)
    name = index.data(Qt.ItemDataRole.DisplayRole)
    assert name == "Ghost (unresolved)"
    font = index.data(Qt.ItemDataRole.FontRole)
    assert isinstance(font, QFont)
    assert font.italic()


def test_double_click_opens_item_details(qtbot, conn, monkeypatch) -> None:
    page = make_page(qtbot, conn)
    opened: list[str] = []

    class FakeDialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, connection, item_id, parent=None):
            opened.append(item_id)
            self._connection = connection

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(catalog_module, "ItemDetailsDialog", FakeDialog)
    page._open_item(proxy_index(page, ITEM_ALPHA, COL_NAME))
    assert opened == [ITEM_ALPHA]


def test_bulk_buttons_track_the_selection(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert page._view.selectionMode() == QTableView.SelectionMode.ExtendedSelection
    assert page._view.selectionBehavior() == QTableView.SelectionBehavior.SelectRows
    assert page._set_owned_button.isEnabled() is False
    assert page._set_unowned_button.isEnabled() is False
    assert page._selection_label.text() == "No selection"

    before = database.list_progress(conn)
    qtbot.mouseClick(page._set_owned_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page._set_unowned_button, Qt.MouseButton.LeftButton)
    assert database.list_progress(conn) == before

    select_rows(page, [ITEM_BRAVO])
    assert page._selection_label.text() == "1 selected"
    assert page._set_owned_button.isEnabled() is True
    assert page._set_unowned_button.isEnabled() is True


def test_bulk_set_owned_changes_only_the_selected_rows(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    assert get_progress(conn, ITEM_DELTA) is None
    assert get_progress(conn, ITEM_EPSILON) is None

    select_rows(page, [ITEM_BRAVO, ITEM_DELTA, ITEM_EPSILON])
    assert page.selected_item_ids() == [ITEM_BRAVO, ITEM_DELTA, ITEM_EPSILON]
    assert page._selection_label.text() == "3 selected"

    qtbot.mouseClick(page._set_owned_button, Qt.MouseButton.LeftButton)

    bravo = get_progress(conn, ITEM_BRAVO)
    assert bravo.owned is True
    assert bravo.highest_credited_rank == 10
    for item_id in (ITEM_DELTA, ITEM_EPSILON):
        progress = get_progress(conn, item_id)
        assert progress is not None
        assert progress.owned is True
        assert progress.highest_credited_rank == 0
    # Exactly the selected rows gained progress; the others are untouched.
    assert {row.item_id for row in database.list_progress(conn)} == set(ALL_ITEMS)
    assert get_progress(conn, ITEM_ALPHA).owned is True
    assert get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30
    assert get_progress(conn, ITEM_GAMMA).owned is True

    # The refreshed table shows the new check state.
    for item_id in (ITEM_BRAVO, ITEM_DELTA, ITEM_EPSILON):
        state = proxy_index(page, item_id, COL_OWNED).data(
            Qt.ItemDataRole.CheckStateRole
        )
        assert state == Qt.CheckState.Checked
    # The refresh clears the selection and disables the bulk actions, so a
    # second click cannot repeat the write.
    assert page.selected_item_ids() == []
    assert page._set_owned_button.isEnabled() is False
    assert page._set_unowned_button.isEnabled() is False
    assert page._selection_label.text() == "No selection"
    settled = database.list_progress(conn)
    qtbot.mouseClick(page._set_owned_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(page._set_unowned_button, Qt.MouseButton.LeftButton)
    assert database.list_progress(conn) == settled


def test_bulk_actions_clear_when_the_selection_is_dropped(qtbot, conn) -> None:
    """A reset drops the selection, so the actions must become unavailable."""

    def assert_unavailable() -> None:
        assert page.selected_item_ids() == []
        assert page._set_owned_button.isEnabled() is False
        assert page._set_unowned_button.isEnabled() is False
        assert page._selection_label.text() == "No selection"

    page = make_page(qtbot, conn)

    select_rows(page, [ITEM_ALPHA, ITEM_BRAVO])
    page.refresh()
    assert_unavailable()

    select_rows(page, [ITEM_ALPHA, ITEM_BRAVO])
    page._search.setText("a")
    assert_unavailable()
    page._search.setText("")

    select_rows(page, [ITEM_ALPHA, ITEM_BRAVO])
    page._category.setCurrentIndex(page._category.findText("primary"))
    assert_unavailable()

    # Sorting keeps the selection rather than dropping it.
    page._category.setCurrentIndex(0)
    select_rows(page, [ITEM_ALPHA, ITEM_BRAVO])
    page._view.sortByColumn(COL_RANK, Qt.SortOrder.DescendingOrder)
    assert page.selected_item_ids() == [ITEM_ALPHA, ITEM_BRAVO]
    assert page._set_owned_button.isEnabled() is True


def test_bulk_apply_resolves_selection_through_sort_and_filter(qtbot, conn) -> None:
    page = make_page(qtbot, conn)
    # Gamma is already mastered at rank 40 with five Forma, not owned.
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_GAMMA,
            highest_credited_rank=40,
            owned=False,
            crafted=True,
            gilded=True,
            forma_count=5,
        ),
        policy=POLICY_RANK40,
    )
    page.refresh()
    assert visible(page)[-1] == ITEM_GAMMA

    page._view.sortByColumn(COL_RANK, Qt.SortOrder.DescendingOrder)
    assert visible(page)[0] == ITEM_GAMMA

    page._category.setCurrentIndex(page._category.findText("weapon"))
    assert visible(page) == [ITEM_GAMMA]
    index = proxy_index(page, ITEM_GAMMA, COL_NAME)
    assert index.row() == 0
    source_row = page._proxy.mapToSource(index).row()
    assert page._model.overview_row(source_row).item_id == ITEM_GAMMA
    assert source_row != 0  # proxy row 0 is not the canonical row 0

    select_rows(page, [ITEM_GAMMA])
    assert page.selected_item_ids() == [ITEM_GAMMA]
    qtbot.mouseClick(page._set_owned_button, Qt.MouseButton.LeftButton)

    gamma = get_progress(conn, ITEM_GAMMA)
    assert gamma.owned is True
    assert gamma.highest_credited_rank == 40
    assert gamma.forma_count == 5
    assert gamma.gilded is True
    overview = get_catalog_overview(conn, ITEM_GAMMA)
    assert overview.earned_mastery == 4000
    assert overview.mastered is True
    # Unselected rows are untouched.
    assert get_progress(conn, ITEM_ALPHA).owned is True
    assert get_progress(conn, ITEM_DELTA) is None


def test_bulk_set_not_owned_preserves_every_other_field(qtbot, conn) -> None:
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
    assert ITEM_EPSILON not in visible(page)  # ignored rows are hidden
    page._ignored.setCurrentIndex(page._ignored.findText("All"))
    assert ITEM_EPSILON in visible(page)

    before = get_progress(conn, ITEM_EPSILON)
    select_rows(page, [ITEM_EPSILON])
    qtbot.mouseClick(page._set_unowned_button, Qt.MouseButton.LeftButton)

    after = get_progress(conn, ITEM_EPSILON)
    assert after.owned is False
    assert after == replace(before, owned=False, updated_at=after.updated_at)
    assert after.ignored is True
    assert after.priority == 2
    assert after.notes == "leave me alone"
    assert after.forma_count == 3
    assert after.gilded is True
    assert after.highest_credited_rank == 12


def test_bulk_apply_reports_a_real_database_failure(qtbot, conn, monkeypatch) -> None:
    """A failing database write must be reported, never silently dropped."""
    page = make_page(qtbot, conn)
    before = database.list_progress(conn)
    reported: list[tuple] = []

    def record(*args, **kwargs):
        reported.append(args)

    monkeypatch.setattr(catalog_module.QMessageBox, "critical", record)
    # A real sqlite3.IntegrityError, not a mocked exception type: the
    # errors this write path actually raises come from SQLite.
    conn.execute(
        "CREATE TRIGGER block_progress_update BEFORE UPDATE ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked by test trigger'); END"
    )

    select_rows(page, [ITEM_BRAVO, ITEM_DELTA])
    qtbot.mouseClick(page._set_owned_button, Qt.MouseButton.LeftButton)

    assert len(reported) == 1
    assert reported[0][0] is page
    assert reported[0][1] == "Ownership not changed"
    assert "blocked by test trigger" in reported[0][2]
    assert database.list_progress(conn) == before
    # The table is refreshed and still shows the committed state.
    state = proxy_index(page, ITEM_BRAVO, COL_OWNED).data(
        Qt.ItemDataRole.CheckStateRole
    )
    assert state == Qt.CheckState.Unchecked
