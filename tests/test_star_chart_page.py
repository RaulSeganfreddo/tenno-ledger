"""GUI tests for the Star Chart page."""

from PySide6.QtWidgets import QLabel

from tenno_ledger.services.profile_import import (
    apply_import,
    parse_profile,
    plan_import,
)
from tenno_ledger.ui.star_chart import SHOW_FILTERS, StarChartPage

from source_helpers import (
    NODE,
    full_profile,
    install_source_catalog,
    make_source,
    mission,
    sample_sources,
)
from ui_helpers import install_sample_catalog

HOSTILE = "<img src='file:///etc/passwd'><b>Node</b>"


def make_page(qtbot, conn) -> StarChartPage:
    page = StarChartPage(conn)
    qtbot.addWidget(page)
    return page


def import_sources(conn, tmp_path, **options) -> None:
    text = full_profile(("/Lotus/Unknown", 0), **options)
    apply_import(conn, plan_import(conn, parse_profile(text)), tmp_path / "backups")


def shown(page: StarChartPage) -> dict[str, list[list[str]]]:
    """The visible rows, keyed by the text of their group row."""
    tree = page._tree

    def texts(item) -> list[str]:
        return [item.text(column) for column in range(tree.columnCount())]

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
