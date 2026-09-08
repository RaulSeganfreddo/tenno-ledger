"""GUI tests for the Dashboard page."""

from PySide6.QtWidgets import QGroupBox

from tenno_ledger.ui.dashboard import DashboardPage

from ui_helpers import (
    add_unresolved,
    install_sample_catalog,
    seed_progress,
)


def make_dashboard(qtbot, conn) -> DashboardPage:
    install_sample_catalog(conn)
    seed_progress(conn)
    page = DashboardPage(conn)
    qtbot.addWidget(page)
    return page


def test_headline_values_and_stats(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    page.refresh()
    assert page._earned_value.text() == "9,000"
    assert page._remaining_value.text() == "7,000"
    assert page._progress.maximum() == 16000
    assert page._progress.value() == 9000
    assert page._stats["catalog_items"].text() == "5"
    assert page._stats["tracked_items"].text() == "4"
    assert page._stats["mastered_items"].text() == "2"
    assert page._stats["owned_items"].text() == "2"
    assert page._stats["ignored_items"].text() == "0"
    assert page._stats["unresolved_items"].text() == "0"


def test_terminology_matches_the_contract(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    titles = {
        group.title()
        for group in page.findChildren(QGroupBox)
    }
    assert "Tracked equipment Mastery" in titles
    assert "Remaining Mastery in this catalog" in titles
    assert "Account Mastery" not in titles
    note = page._note.text().lower()
    assert "not account mastery" in note


def test_unresolved_progress_is_counted_separately(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    add_unresolved(conn)
    page.refresh()
    assert page._stats["unresolved_items"].text() == "1"
    # Unresolved progress never changes the tracked Mastery totals.
    assert page._earned_value.text() == "9,000"
