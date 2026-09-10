"""GUI tests for the Dashboard page."""

from PySide6.QtWidgets import QGroupBox

from tenno_ledger.db import get_catalog_overview, overview_policy, upsert_progress
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize
from tenno_ledger.ui.dashboard import DashboardPage

from ui_helpers import (
    ITEM_EPSILON,
    add_unresolved,
    install_sample_catalog,
    sample_items,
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


def test_ignored_items_leave_totals_and_are_disclosed(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True, ignored=True
        ),
        policy=overview_policy(epsilon),
    )
    page.refresh()
    assert page._earned_value.text() == "9,000"
    assert page._remaining_value.text() == "4,000"
    assert page._progress.maximum() == 13000
    assert page._stats["ignored_items"].text() == "1"
    assert page._stats["tracked_items"].text() == "3"
    assert "ignored item(s) are excluded" in page._note.text()


def test_inactive_progress_stays_in_total_and_bar_covers_active_items(
    qtbot, conn
) -> None:
    page = make_dashboard(qtbot, conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True
        ),
        policy=overview_policy(epsilon),
    )
    source = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )
    reduced = build_snapshot(
        sample_items()[:3], [source], generated_at="2026-08-26T12:00:00Z"
    )
    install_bundled_catalog(conn, snapshot_text=serialize(reduced))
    page.refresh()
    assert page._earned_value.text() == "12,000"
    assert page._remaining_value.text() == "4,000"
    assert page._progress.maximum() == 13000
    assert page._progress.value() == 9000
    note = page._note.text()
    assert "3,000 Mastery from 1 item(s) no longer in the active catalog" in note
    assert "bar covers active items only" in note
