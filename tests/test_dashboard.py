"""GUI tests for the Dashboard page."""

import pytest
from PySide6.QtWidgets import QLabel, QPushButton

from tenno_ledger.db import (
    ProfileImportState,
    get_catalog_overview,
    overview_policy,
    replace_profile_import_state,
    set_source_marks,
    upsert_progress,
)
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize
from tenno_ledger.ui.dashboard import DashboardPage

from source_helpers import install_source_catalog, seed_source_progress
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


def account_dashboard(qtbot, conn, *, unmatched: int = 0) -> DashboardPage:
    """Equipment 9,000; Gaia 24; Piloting 4 of 10; one unknown source."""
    install_source_catalog(conn)
    seed_progress(conn)
    seed_source_progress(conn)
    conn.execute("DELETE FROM user_source_progress WHERE source_id = 'de:Gone'")
    replace_profile_import_state(
        conn, ProfileImportState("2026-12-27T10:00:00Z", unmatched, 0, 0)
    )
    page = DashboardPage(conn)
    qtbot.addWidget(page)
    return page


def test_account_mastery_after_an_import(qtbot, conn) -> None:
    page = account_dashboard(qtbot, conn)
    assert not page._account_card.isHidden()
    assert page._account_title.text() == "Account Mastery"
    assert page._account_total.text() == "15,024"
    assert page._account_rank.text() == "2"
    assert page._account_rank_label.text() == "Mastery Rank reached by points"
    assert page._account_next.text() == "7,476 to Mastery Rank 3"
    assert page._account_date.text() == "Profile imported on 2026-12-27"
    assert page._account_meter.fraction == pytest.approx(5_024 / 12_500)
    assert [tuple(label.text() for label in labels) for labels in page._part_labels] == [
        ("Equipment", "9,000", "of 16,000"),
        ("Star Chart", "24", "of 2,024"),
        ("Steel Path", "0", "of 2,024"),
        ("Drifter Intrinsics", "0", "of 15,000"),
        ("Railjack Intrinsics", "6,000", "of 15,000"),
    ]
    # The equipment total keeps its own name and value.
    assert page._earned.text() == "9,000"
    note = page._note.text()
    assert "not account Mastery" not in note
    assert "only after its test" in note
    assert "could not be counted" not in note


def test_gaps_make_the_account_total_a_minimum(qtbot, conn) -> None:
    page = account_dashboard(qtbot, conn, unmatched=2)
    assert page._account_total.text() == "At least 15,024"
    assert page._account_rank.text() == "At least 2"
    assert page._account_next.text() == "At most 7,476 to Mastery Rank 3"
    assert "2 imported or restored entries could not be counted" in page._note.text()


def test_gilded_items_are_disclosed_as_an_assumption(qtbot, conn) -> None:
    page = account_dashboard(qtbot, conn)
    assert "gilding" not in page._note.text()
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True),
        policy=overview_policy(epsilon),
    )
    page.refresh()
    assert page._account_total.text() == "18,024"
    assert "1 item(s) that need gilding are gilded" in page._note.text()


def test_the_way_to_an_account_total_depends_on_the_catalog(qtbot, conn) -> None:
    page = make_dashboard(qtbot, conn)  # a catalog without sources
    assert "build the catalog again" in page._note.text()
    install_source_catalog(conn)
    page.refresh()
    assert "build the catalog" not in page._note.text()
    assert "Import your profile to see them" in page._note.text()


def test_removing_the_import_removes_the_account_total(qtbot, conn) -> None:
    page = account_dashboard(qtbot, conn)
    replace_profile_import_state(conn, None)
    page.refresh()
    assert page._account_card.isHidden()
    assert page._account_title.text() == page._account_total.text() == ""
    assert "not account Mastery" in page._note.text()


def test_marks_are_included_and_disclosed(qtbot, conn) -> None:
    page = account_dashboard(qtbot, conn)
    assert "your marks" not in page._note.text()
    set_source_marks(conn, "de:SolNode1", steel_path=True)
    set_source_marks(conn, "de:LPS_DRIFT_RIDING", level=2)
    page.refresh()
    assert page._account_total.text() == "18,048"
    assert (
        "It includes 3,024 Mastery that rests only on your marks, on 2 mission(s), "
        "Junction(s), or Intrinsic(s)." in page._note.text()
    )
