"""GUI tests for the Catalog page: model, filters, inline Owned toggle."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog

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
