"""Domain tests for the read-side views added for the UI."""

import pytest

from tenno_ledger.db import (
    catalog_overview,
    get_catalog_overview,
    mastery_totals,
    overview_policy,
    set_progress_owned,
    upsert_progress,
)
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize

from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    add_unresolved,
    install_sample_catalog,
    sample_items,
    seed_progress,
)


def test_catalog_overview_rows_and_ordering(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    rows = catalog_overview(conn)
    by_id = {row.item_id: row for row in rows}
    assert [row.item_id for row in rows] == [
        ITEM_ALPHA,
        ITEM_BRAVO,
        ITEM_DELTA,
        ITEM_EPSILON,
        ITEM_GAMMA,
    ]
    alpha = by_id[ITEM_ALPHA]
    assert alpha.name == "Alpha"
    assert alpha.unresolved is False
    assert alpha.is_active is True
    assert alpha.has_progress is True
    assert alpha.max_mastery == 3000
    assert alpha.earned_mastery == 3000
    assert alpha.mastered is True
    bravo = by_id[ITEM_BRAVO]
    assert bravo.earned_mastery == 2000
    assert bravo.mastered is False
    delta = by_id[ITEM_DELTA]
    assert delta.mastery_kind == "none"
    assert delta.max_mastery == 0
    assert delta.mastered is None
    assert delta.has_progress is False
    gamma = by_id[ITEM_GAMMA]
    assert gamma.max_mastery == 4000
    assert gamma.earned_mastery == 4000
    assert gamma.mastered is True


def test_catalog_overview_places_unresolved_last(conn) -> None:
    install_sample_catalog(conn)
    add_unresolved(conn, name="Ghost")
    rows = catalog_overview(conn)
    assert rows[-1].item_id == GHOST
    ghost = rows[-1]
    assert ghost.unresolved is True
    assert ghost.name == "Ghost"
    assert ghost.category is None
    assert ghost.is_active is None
    assert ghost.max_mastery == 0
    assert ghost.mastered is None


def test_get_catalog_overview_single_and_missing(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    assert get_catalog_overview(conn, ITEM_ALPHA).name == "Alpha"
    assert get_catalog_overview(conn, "de:/Lotus/None") is None


def test_set_progress_owned_toggles_only_owned(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    before = get_catalog_overview(conn, ITEM_BRAVO)
    assert before.owned is False
    set_progress_owned(conn, ITEM_BRAVO, True)
    after = get_catalog_overview(conn, ITEM_BRAVO)
    assert after.owned is True
    assert after.highest_credited_rank == before.highest_credited_rank
    assert after.updated_at >= before.updated_at


def test_mastery_totals_with_sample_catalog(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    totals = mastery_totals(conn)
    assert totals.catalog_items == 5
    assert totals.tracked_items == 4  # Delta is not counted
    assert totals.tracked_mastery == 16000  # Alpha+Bravo+Gamma+Epsilon
    assert totals.earned_mastery == 9000
    assert totals.remaining_mastery == 7000
    assert totals.mastered_items == 2  # Alpha and Gamma
    assert totals.owned_items == 2
    assert totals.ignored_items == 0
    assert totals.unresolved_items == 0


def test_mastery_totals_exclude_ignored_and_unresolved(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON,
            highest_credited_rank=10,
            gilded=True,
            owned=True,
            ignored=True,
        ),
        policy=overview_policy(epsilon),
    )
    add_unresolved(conn)
    totals = mastery_totals(conn)
    # Ignored rows are reported but leave every aggregate.
    assert totals.ignored_items == 1
    assert totals.unresolved_items == 1
    assert totals.owned_items == 2  # Alpha and Gamma only
    assert totals.tracked_items == 3  # Epsilon is ignored, Delta is uncounted
    assert totals.tracked_mastery == 13000
    assert totals.earned_mastery == 9000  # ignored and unresolved never contribute
    assert totals.mastered_items == 2


def test_tombstoned_catalog_item_with_progress_still_listed(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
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
    rows = {row.item_id: row for row in catalog_overview(conn)}
    epsilon = rows[ITEM_EPSILON]
    assert epsilon.is_active is False
    assert epsilon.unresolved is False
    assert epsilon.earned_mastery == 3000
    assert epsilon.mastered is True
    totals = mastery_totals(conn)
    # Mastery earned on a tombstoned item stays in the headline total and
    # is disclosed separately; only the active catalog defines the rest.
    assert totals.earned_mastery == 12000
    assert totals.earned_inactive_mastery == 3000
    assert totals.inactive_tracked_items == 1
    assert totals.tracked_mastery == 13000
    assert totals.remaining_mastery == 4000
    assert totals.mastered_items == 3  # Alpha, Gamma and tombstoned Epsilon


def test_mastery_totals_ignore_inactive_item_without_progress(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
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
    totals = mastery_totals(conn)
    # Epsilon has no progress row, so its tombstone changes nothing.
    assert totals.earned_mastery == 9000
    assert totals.earned_inactive_mastery == 0
    assert totals.inactive_tracked_items == 0
    assert totals.mastered_items == 2
