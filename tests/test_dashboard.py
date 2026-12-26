"""GUI tests for the Dashboard page."""

import pytest
from PySide6.QtWidgets import QLabel, QPushButton

from tenno_ledger.db import get_catalog_overview, overview_policy, upsert_progress
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize
from tenno_ledger.ui.dashboard import DashboardPage

from ui_helpers import (
    ITEM_BRAVO,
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


def shown_groups(page: DashboardPage) -> list:
    return [row for row in page._group_rows if not row.isHidden()]


def test_headline_values_and_stats(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    page.refresh()
    assert page._earned.text() == "9,000"
    assert page._remaining.text() == "7,000 remaining in this catalog"
    assert page._maximum.text() == "of 16,000"
    assert page._meter.fraction == pytest.approx(9000 / 16000)
    assert page._percent.text() == "56.2% complete"
    counts = {key: label.text() for key, label in page._counts.items()}
    assert counts == {"mastered": "2", "in_progress": "1", "not_started": "1"}
    assert page._welcome.isHidden() is True


def test_terminology_matches_the_contract(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    texts = {label.text() for label in page.findChildren(QLabel)}
    assert "Tracked equipment Mastery" in texts
    assert "7,000 remaining in this catalog" in texts
    assert "Account Mastery" not in texts
    note = page._note.text().lower()
    assert "not account mastery" in note


def test_unresolved_progress_is_counted_separately(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    add_unresolved(conn)
    page.refresh()
    assert "1 item(s) with saved progress are not in the catalog" in page._note.text()
    # Unresolved progress never changes the tracked Mastery totals.
    assert page._earned.text() == "9,000"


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
    assert page._earned.text() == "9,000"
    assert page._remaining.text() == "4,000 remaining in this catalog"
    assert page._maximum.text() == "of 13,000"
    assert sum(row.progress.total for row in shown_groups(page)) == 3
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
    assert page._earned.text() == "12,000"
    assert page._remaining.text() == "4,000 remaining in this catalog"
    assert page._maximum.text() == "of 13,000"
    assert page._meter.fraction == pytest.approx(9000 / 13000)
    note = page._note.text()
    assert "3,000 Mastery from 1 item(s) no longer in the active catalog" in note
    assert "bar covers active items only" in note


def test_groups_and_closest_items(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)
    assert [
        (row.text(), row.progress.mastered, row.progress.total)
        for row in shown_groups(page)
    ] == [("Warframes", 0, 1), ("Modular", 0, 1), ("Other", 2, 2)]
    closest = [row for row in page._closest_rows if not row.isHidden()]
    assert [row.row.item_id for row in closest] == [ITEM_BRAVO]
    assert closest[0].accessibleName() == "Bravo: Rank 10 / 30"
    assert page._closest_empty.isHidden() is True


def test_first_run_offers_the_profile_import(qtbot, conn) -> None:
    install_sample_catalog(conn)
    page = DashboardPage(conn)
    qtbot.addWidget(page)
    assert page._welcome.isHidden() is False
    assert page._closest_empty.isHidden() is False
    with qtbot.waitSignal(page.import_requested):
        page._welcome.findChild(QPushButton).click()
