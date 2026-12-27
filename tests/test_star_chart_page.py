"""GUI tests for the Star Chart page."""

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMessageBox,
    QStyle,
    QStyleOptionViewItem,
    QTreeWidgetItem,
)

from tenno_ledger.services.profile_import import (
    apply_import,
    parse_profile,
    plan_import,
)
from tenno_ledger.ui.editing import ProgressEditor
from tenno_ledger.ui.star_chart import SHOW_FILTERS, StarChartPage
from tenno_ledger.ui.widgets import NumberField, UndoBar

from source_helpers import (
    MOVED_JUNCTION,
    NODE,
    PILOTING,
    RIDING,
    full_profile,
    install_source_catalog,
    make_source,
    mission,
    sample_sources,
    set_stored,
    stored_values,
)
from ui_helpers import install_sample_catalog

HOSTILE = "<img src='file:///etc/passwd'><b>Node</b>"


def make_page(qtbot, conn) -> StarChartPage:
    page = StarChartPage(conn, ProgressEditor(conn))
    qtbot.addWidget(page)
    return page


def import_sources(conn, tmp_path, **options) -> None:
    text = full_profile(("/Lotus/Unknown", 0), **options)
    apply_import(conn, plan_import(conn, parse_profile(text)), tmp_path / "backups")


def shown(page: StarChartPage) -> dict[str, list[list[str]]]:
    """The visible rows, keyed by the text of their group row."""
    tree = page._tree

    def texts(item) -> list[str]:
        values = [item.text(column) for column in range(tree.columnCount())]
        for column in range(tree.columnCount()):
            holder = tree.itemWidget(item, column)
            if holder is not None:  # a number field covers the cell
                values[column] = holder.findChild(NumberField).text()
        return values

    return {
        " | ".join(texts(group)): [
            texts(group.child(number)) for number in range(group.childCount())
        ]
        for group in (
            tree.topLevelItem(number) for number in range(tree.topLevelItemCount())
        )
    }


def set_filter(page: StarChartPage, key: str) -> None:
    page._show.setCurrentIndex(list(SHOW_FILTERS).index(key))


def test_without_an_import_nothing_is_claimed(qtbot, conn) -> None:
    install_source_catalog(conn)
    page = make_page(qtbot, conn)
    assert shown(page) == {}
    assert page._views.currentWidget() is page._empty
    assert "Import your profile" in page._empty_text.text()
    assert page._summary.isHidden() and not page._show.isEnabled()
    with qtbot.waitSignal(page.import_requested):
        page._import_button.click()


def test_a_catalog_without_sources_is_explained(qtbot, conn) -> None:
    install_sample_catalog(conn)
    page = make_page(qtbot, conn)
    assert page._views.currentWidget() is page._empty
    assert "no Star Chart data" in page._empty_text.text()
    assert page._import_button.isHidden()


def test_rows_show_points_progress_and_what_is_left(qtbot, conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_sources(
        conn,
        tmp_path,
        missions=(mission("SolNode1", Tier=1), mission("EarthToVenusJunction")),
        skills={"LPS_PILOTING": 4},
    )
    page = make_page(qtbot, conn)
    done, todo = "Completed", "Not completed"
    assert shown(page) == {
        "Earth |  |  | 2 / 2 | 1 / 2 | 1,000": [
            ["Gaia", "Mission", "24", done, done, "0"],
            ["Venus Junction", "Junction", "1,000", done, todo, "1,000"],
        ],
        "Eris |  |  | 0 / 1 | 0 / 1 | 2,000": [
            ["Sedna Junction", "Junction", "1,000", todo, todo, "2,000"],
        ],
        "Drifter Intrinsics |  |  | 0 / 10 |  | 15,000": [
            ["Riding", "Intrinsic", "1,500 per rank", "Rank 0 / 10", "", "15,000"],
        ],
        "Railjack Intrinsics |  |  | 4 / 10 |  | 9,000": [
            ["Piloting", "Intrinsic", "1,500 per rank", "Rank 4 / 10", "", "9,000"],
        ],
    }
    summary = page._summary.text()
    assert "2 of 3 missions and Junctions completed, 1 on the Steel Path" in summary
    assert "27,000 Mastery left" in summary


def test_filters_show_what_is_missing(qtbot, conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_sources(
        conn,
        tmp_path,
        missions=(mission("SolNode1", Tier=1), mission("EarthToVenusJunction")),
        skills={"LPS_PILOTING": 10},
    )
    page = make_page(qtbot, conn)

    def names() -> list[str]:
        return [row[0] for rows in shown(page).values() for row in rows]

    set_filter(page, "left")
    assert names() == ["Venus Junction", "Sedna Junction", "Riding"]
    # A group keeps its own numbers, and opens to show the matches.
    assert "Earth |  |  | 2 / 2 | 1 / 2 | 1,000" in shown(page)
    assert page._tree.topLevelItem(0).isExpanded()
    set_filter(page, "normal")
    assert names() == ["Sedna Junction"]
    set_filter(page, "steel_path")
    assert names() == ["Venus Junction", "Sedna Junction"]
    set_filter(page, "all")
    assert len(names()) == 5
    assert not page._tree.topLevelItem(0).isExpanded()


def test_a_source_the_catalog_dropped_is_never_something_to_do(
    qtbot, conn, tmp_path
) -> None:
    install_source_catalog(conn)
    import_sources(conn, tmp_path, missions=(mission("SolNode1"),))
    install_source_catalog(
        conn, [source for source in sample_sources() if source.id != NODE]
    )
    page = make_page(qtbot, conn)
    earth = shown(page)["Earth |  |  | 0 / 1 | 0 / 1 | 2,000"]
    assert earth[0] == [
        "Gaia (no longer in the catalog)",
        "Mission",
        "24",
        "Completed",
        "Not completed",
        "0",
    ]
    assert "0 of 2 missions and Junctions completed" in page._summary.text()
    assert "34,000 Mastery left" in page._summary.text()
    for key in ("left", "normal", "steel_path"):
        set_filter(page, key)
        names = [row[0] for rows in shown(page).values() for row in rows]
        assert "Venus Junction" in names
        assert not any(name.startswith("Gaia") for name in names)


def test_a_filter_without_matches_says_so(qtbot, conn, tmp_path) -> None:
    install_source_catalog(conn, [make_source("SolNode1", name="Gaia")])
    import_sources(conn, tmp_path, missions=(mission("SolNode1", Tier=1),))
    page = make_page(qtbot, conn)
    set_filter(page, "left")
    assert page._views.currentWidget() is page._nothing_left
    set_filter(page, "all")
    assert page._views.currentWidget() is page._tree


def test_refresh_keeps_the_filter_and_the_open_groups(qtbot, conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_sources(conn, tmp_path, missions=(mission("SolNode1"),))
    page = make_page(qtbot, conn)
    page._tree.topLevelItem(1).setExpanded(True)
    import_sources(conn, tmp_path, missions=(mission("SolNode1", Tier=1),))
    page.refresh()
    assert not page._tree.topLevelItem(0).isExpanded()
    assert page._tree.topLevelItem(1).isExpanded()
    assert shown(page)["Earth |  |  | 1 / 2 | 1 / 2 | 2,000"][0][4] == "Completed"


def test_catalog_text_is_shown_as_it_is(qtbot, conn, tmp_path) -> None:
    install_source_catalog(
        conn, [*sample_sources(), make_source("SolNode9", name=HOSTILE, group=HOSTILE)]
    )
    import_sources(conn, tmp_path, missions=(mission("SolNode1"),))
    page = make_page(qtbot, conn)
    rows = [row[0] for group in shown(page).values() for row in group]
    assert HOSTILE in rows
    for label in page.findChildren(QLabel):
        assert HOSTILE not in label.text()


# --- marking by hand ----------------------------------------------------------

PROGRESS, STEEL = 3, 4


def imported_page(qtbot, conn, tmp_path, **options) -> StarChartPage:
    """A shown page after an import, with every group open."""
    install_source_catalog(conn, options.pop("sources", None))
    import_sources(conn, tmp_path, **options)
    page = make_page(qtbot, conn)
    page.resize(1100, 600)
    page.show()
    page._tree.expandAll()
    return page


def row_of(page: StarChartPage, name: str) -> QTreeWidgetItem:
    for group in page._group_items():
        for number in range(group.childCount()):
            if group.child(number).text(0).startswith(name):
                return group.child(number)
    raise AssertionError(f"no row {name!r}")


def box(item: QTreeWidgetItem, column: int) -> Qt.CheckState | None:
    if item.data(column, Qt.ItemDataRole.CheckStateRole) is None:
        return None
    return item.checkState(column)


def click_box(qtbot, page: StarChartPage, item, column: int) -> None:
    """A real mouse click on the check box of one cell."""
    tree = page._tree
    option = QStyleOptionViewItem()
    tree.initViewItemOption(option)
    option.rect = tree.visualRect(tree.indexFromItem(item, column))
    option.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
    rect = tree.style().subElementRect(
        QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, tree
    )
    qtbot.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())


def field_of(page: StarChartPage, name: str) -> NumberField:
    holder = page._tree.itemWidget(row_of(page, name), PROGRESS)
    return holder.findChild(NumberField)


def test_only_unconfirmed_progress_has_a_control(qtbot, conn, tmp_path) -> None:
    page = imported_page(
        qtbot,
        conn,
        tmp_path,
        missions=(mission("SolNode1", Tier=1), mission("EarthToVenusJunction")),
        skills={"LPS_PILOTING": 10, "LPS_DRIFT_RIDING": 4},
    )
    boxes = {
        name: (box(row_of(page, name), PROGRESS), box(row_of(page, name), STEEL))
        for name in ("Gaia", "Venus", "Sedna", "Piloting", "Riding")
    }
    off = Qt.CheckState.Unchecked
    assert boxes == {
        "Gaia": (None, None),
        "Venus": (None, off),
        "Sedna": (off, off),
        "Piloting": (None, None),
        "Riding": (None, None),
    }
    assert page._tree.itemWidget(row_of(page, "Piloting"), PROGRESS) is None
    assert row_of(page, "Piloting").text(PROGRESS) == "Rank 10 / 10"
    riding = field_of(page, "Riding")
    assert (riding.minimum(), riding.maximum(), riding.value()) == (4, 10, 4)
    for group in page._group_items():
        assert box(group, PROGRESS) is None and box(group, STEEL) is None


def test_a_click_marks_and_unmarks(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    sedna = row_of(page, "Sedna")
    earth_text = page._group_items()[0].text(5)
    click_box(qtbot, page, sedna, STEEL)
    assert stored_values(conn) == {MOVED_JUNCTION: (0, 0, 1, 1)}
    assert (sedna.text(PROGRESS), sedna.text(STEEL)) == ("Marked by you",) * 2
    assert box(sedna, PROGRESS) == box(sedna, STEEL) == Qt.CheckState.Checked
    assert sedna.text(5) == "0"
    eris = page._group_items()[1]
    assert [eris.text(column) for column in (3, 4, 5)] == ["1 / 1", "1 / 1", "0"]
    assert "1 of 3 missions and Junctions completed, 1 on" in page._summary.text()
    assert page._group_items()[0].text(5) == earth_text

    click_box(qtbot, page, sedna, PROGRESS)  # takes the Steel Path along
    assert stored_values(conn) == {}
    assert (sedna.text(PROGRESS), sedna.text(STEEL)) == ("Not completed",) * 2
    assert box(sedna, STEEL) == Qt.CheckState.Unchecked
    assert [eris.text(column) for column in (3, 4, 5)] == ["0 / 1", "0 / 1", "2,000"]


def test_a_click_beside_the_box_marks_nothing(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    tree = page._tree
    cell = tree.visualRect(tree.indexFromItem(row_of(page, "Gaia"), PROGRESS))
    for position in (cell.center(), tree.visualItemRect(row_of(page, "Gaia")).center()):
        qtbot.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=position)
    assert stored_values(conn) == {}


def test_marking_by_keyboard(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    tree = page._tree
    gaia = row_of(page, "Gaia")
    tree.setFocus()
    tree.setCurrentItem(gaia, 0)
    for _ in range(PROGRESS):
        qtbot.keyClick(tree, Qt.Key.Key_Right)
    assert (tree.currentItem(), tree.currentColumn()) == (gaia, PROGRESS)
    qtbot.keyClick(tree, Qt.Key.Key_Space)
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}
    qtbot.keyClick(tree, Qt.Key.Key_Right)
    qtbot.keyClick(tree, Qt.Key.Key_Space)
    assert stored_values(conn) == {NODE: (0, 0, 1, 1)}
    qtbot.keyClick(tree, Qt.Key.Key_Space)
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}

    riding = row_of(page, "Riding")
    tree.setCurrentItem(riding, PROGRESS)
    qtbot.keyClick(tree, Qt.Key.Key_Return)
    field = field_of(page, "Riding")
    assert page.focusWidget() is field
    qtbot.keyClick(field, Qt.Key.Key_Up)
    assert stored_values(conn)[RIDING] == (0, 0, 1, 0)


def test_enter_in_a_field_never_moves_to_another_intrinsic(
    qtbot, conn, tmp_path
) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    page.show()
    page._tree.expandAll()
    page._tree.setFocus()
    page._tree.setCurrentItem(row_of(page, "Piloting"), PROGRESS)
    qtbot.keyClick(page._tree, Qt.Key.Key_Return)
    assert page.focusWidget() is field_of(page, "Piloting")

    riding = field_of(page, "Riding")
    riding.setFocus()
    riding.selectAll()
    qtbot.keyClicks(riding, "5")
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        qtbot.keyClick(page.focusWidget(), key)
        assert page.focusWidget() is riding
    qtbot.keyClick(page.focusWidget(), Qt.Key.Key_Up)
    assert stored_values(conn) == {RIDING: (0, 0, 6, 0)}


def test_an_intrinsic_is_marked_within_its_limits(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path, skills={"LPS_PILOTING": 4})
    piloting = row_of(page, "Piloting")
    field = field_of(page, "Piloting")
    assert field.text() == "Rank 4 / 10"
    field.stepDown()
    assert field.value() == 4
    field.setValue(99)
    assert stored_values(conn)[PILOTING] == (4, 0, 10, 0)
    assert field.text() == "Rank 10 / 10, marked by you"
    assert piloting.text(5) == "0"
    assert page._group_items()[3].text(PROGRESS) == "10 / 10"
    QApplication.sendEvent(field, wheel_down())
    assert field.value() == 10
    field.setValue(4)
    assert stored_values(conn)[PILOTING] == (4, 0, 0, 0)
    assert field.text() == "Rank 4 / 10"
    # The field stays: it is never replaced while it can still be used.
    assert field_of(page, "Piloting") is field


def wheel_down() -> QWheelEvent:
    return QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_a_typed_rank_is_saved_when_flushed(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    field = field_of(page, "Piloting")
    field.setFocus()
    field.selectAll()
    qtbot.keyClicks(field, "7")
    assert stored_values(conn) == {}
    assert page.flush() == ""
    assert stored_values(conn) == {PILOTING: (0, 0, 7, 0)}


def test_a_typed_rank_is_saved_before_the_rows_are_rebuilt(
    qtbot, conn, tmp_path
) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    field = field_of(page, "Piloting")
    field.setFocus()
    field.selectAll()
    qtbot.keyClicks(field, "7")
    set_filter(page, "marked")
    assert stored_values(conn) == {PILOTING: (0, 0, 7, 0)}
    assert names_shown(page) == ["Piloting"]


def test_marking_is_announced_and_can_be_undone(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    editor = page._editor
    said: list[str] = []
    editor.announced.connect(said.append)
    gaia, sedna = row_of(page, "Gaia"), row_of(page, "Sedna")
    click_box(qtbot, page, gaia, PROGRESS)
    click_box(qtbot, page, sedna, STEEL)
    click_box(qtbot, page, gaia, STEEL)
    click_box(qtbot, page, sedna, STEEL)
    click_box(qtbot, page, gaia, PROGRESS)
    field_of(page, "Piloting").setValue(2)
    field_of(page, "Piloting").setValue(0)
    assert said == [
        "Marked Gaia as completed",
        "Marked Sedna Junction as completed on the Steel Path",
        "Marked Gaia as completed on the Steel Path",
        "Removed the Steel Path mark of Sedna Junction",
        "Removed the marks of Gaia",
        "Marked Piloting as rank 2",
    ]
    # Stepping the rank back to the start left no step of its own.
    assert editor.undo() == "Removed the marks of Gaia"
    assert (box(gaia, PROGRESS), box(gaia, STEEL)) == (Qt.CheckState.Checked,) * 2
    assert gaia.text(STEEL) == "Marked by you"
    while editor.undo() is not None:
        pass
    assert stored_values(conn) == {}
    assert (box(gaia, PROGRESS), box(sedna, PROGRESS)) == (Qt.CheckState.Unchecked,) * 2


def names_shown(page: StarChartPage) -> list[str]:
    return [row[0] for rows in shown(page).values() for row in rows]


def test_an_edited_row_stays_until_the_filter_changes(qtbot, conn, tmp_path) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    set_filter(page, "normal")
    gaia = row_of(page, "Gaia")
    click_box(qtbot, page, gaia, PROGRESS)
    assert row_of(page, "Gaia") is gaia
    assert "Gaia" in names_shown(page)
    assert "Earth |  |  | 1 / 2 | 0 / 2 | 2,024" in shown(page)
    set_filter(page, "marked")
    assert names_shown(page) == ["Gaia"]
    click_box(qtbot, page, row_of(page, "Gaia"), PROGRESS)
    assert names_shown(page) == ["Gaia"]
    set_filter(page, "normal")
    set_filter(page, "marked")
    assert page._views.currentWidget() is page._nothing_left


def test_an_undo_brings_back_a_row_the_filter_left_out(
    qtbot, conn, tmp_path
) -> None:
    page = imported_page(qtbot, conn, tmp_path)
    click_box(qtbot, page, row_of(page, "Sedna"), PROGRESS)
    field_of(page, "Riding").setValue(10)
    click_box(qtbot, page, row_of(page, "Venus"), PROGRESS)
    click_box(qtbot, page, row_of(page, "Gaia"), PROGRESS)
    set_filter(page, "normal")
    assert page._views.currentWidget() is page._nothing_left
    set_filter(page, "left")
    assert "Riding" not in names_shown(page)
    for _ in range(4):
        page._editor.undo()
    assert names_shown(page) == [
        "Gaia",
        "Venus Junction",
        "Sedna Junction",
        "Riding",
        "Piloting",
    ]
    assert page._views.currentWidget() is page._tree
    assert field_of(page, "Riding").value() == 0


@pytest.mark.parametrize("control", ["box", "field"])
def test_a_failed_write_changes_nothing(
    qtbot, conn, tmp_path, monkeypatch, control: str
) -> None:
    reported: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda parent, title, text: reported.append(text)),
    )
    page = imported_page(qtbot, conn, tmp_path)
    conn.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_source_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    with qtbot.assertNotEmitted(page._editor.history_changed):
        if control == "box":
            gaia = row_of(page, "Gaia")
            click_box(qtbot, page, gaia, PROGRESS)
            assert box(gaia, PROGRESS) == Qt.CheckState.Unchecked
            assert gaia.text(PROGRESS) == "Not completed"
        else:
            field = field_of(page, "Piloting")
            field.setValue(3)
            assert (field.value(), field.text()) == (0, "Rank 0 / 10")
    assert stored_values(conn) == {}
    qtbot.waitUntil(lambda: len(reported) == 1)
    assert "nothing was changed" in reported[0] and "blocked" in reported[0]


def test_a_dropped_source_can_only_lose_its_mark(qtbot, conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_sources(conn, tmp_path, skills={"LPS_PILOTING": 2})
    set_stored(conn, NODE, 0, 0, 1, 0)
    set_stored(conn, PILOTING, 2, 0, 5, 0)
    install_source_catalog(
        conn,
        [source for source in sample_sources() if source.id not in (NODE, PILOTING)],
    )
    page = make_page(qtbot, conn)
    page.resize(1100, 600)
    page.show()
    page._tree.expandAll()
    gaia, piloting = row_of(page, "Gaia"), row_of(page, "Piloting")
    assert (box(gaia, PROGRESS), box(gaia, STEEL)) == (Qt.CheckState.Checked, None)
    assert page._tree.itemWidget(piloting, PROGRESS) is None
    assert piloting.text(PROGRESS) == "Rank 5 / 10, marked by you"
    set_filter(page, "marked")
    assert page._views.currentWidget() is page._nothing_left
    set_filter(page, "all")
    page._tree.expandAll()
    gaia, piloting = row_of(page, "Gaia"), row_of(page, "Piloting")
    click_box(qtbot, page, gaia, PROGRESS)
    click_box(qtbot, page, piloting, PROGRESS)
    assert stored_values(conn) == {PILOTING: (2, 0, 0, 0)}
    assert (box(gaia, PROGRESS), box(piloting, PROGRESS)) == (None, None)
    assert piloting.text(PROGRESS) == "Rank 2 / 10"
    page._editor.undo()
    page._editor.undo()
    assert stored_values(conn) == {NODE: (0, 0, 1, 0), PILOTING: (2, 0, 5, 0)}
    assert box(gaia, PROGRESS) == box(piloting, PROGRESS) == Qt.CheckState.Checked


def test_announcements_show_catalog_text_as_it_is(qtbot, conn, tmp_path) -> None:
    sources = [make_source("SolNode9", name=HOSTILE, group=HOSTILE)]
    page = imported_page(qtbot, conn, tmp_path, sources=sources)
    bar = UndoBar()
    qtbot.addWidget(bar)
    page._editor.announced.connect(bar.announce)
    click_box(qtbot, page, row_of(page, "<img"), PROGRESS)
    assert bar.text() == f"Marked {HOSTILE} as completed"
    assert bar._text.textFormat() == Qt.TextFormat.PlainText
