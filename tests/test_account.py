"""Tests for Account Mastery and the groups of non-item sources."""

import pytest

from tenno_ledger.account import account_mastery, source_groups
from tenno_ledger.db import (
    ProfileImportState,
    get_catalog_overview,
    mastery_totals,
    overview_policy,
    replace_profile_import_state,
    set_progress_ignored,
    source_overview,
    upsert_progress,
)
from tenno_ledger.models import MasterySourceKind, UserItemProgress
from tenno_ledger.services.profile_import import (
    apply_import,
    parse_profile,
    plan_import,
)

from source_helpers import (
    NODE,
    PILOTING,
    full_profile,
    install_source_catalog,
    make_source,
    mission,
    sample_sources,
)
from ui_helpers import (
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_EPSILON,
    install_sample_catalog,
    seed_progress,
)

MISSIONS = (
    mission("SolNode1", Tier=1),
    mission("SolNode2"),
    mission("EarthToVenusJunction"),
)
SKILLS = {"LPS_PILOTING": 4, "LPS_DRIFT_RIDING": 1}


def import_text(conn, tmp_path, text: str) -> None:
    apply_import(conn, plan_import(conn, parse_profile(text)), tmp_path / "backups")


def parts(account) -> dict[str, tuple[int, int]]:
    return {part.label: (part.earned, part.maximum) for part in account.parts}


def test_there_is_no_account_total_before_the_sources_are_imported(
    conn, tmp_path
) -> None:
    install_source_catalog(conn)
    assert account_mastery(conn) is None
    # Equipment alone does not make an account total either.
    import_text(
        conn,
        tmp_path,
        full_profile((ITEM_ALPHA, 450_000), drop=("Missions",)),
    )
    assert get_catalog_overview(conn, ITEM_ALPHA).highest_credited_rank == 30
    assert account_mastery(conn) is None


def test_account_total_adds_every_part(conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_text(
        conn,
        tmp_path,
        full_profile(
            (ITEM_ALPHA, 450_000),
            missions=MISSIONS,
            skills=SKILLS,
        ),
    )
    account = account_mastery(conn)
    equipment = get_catalog_overview(conn, ITEM_ALPHA).earned_mastery
    assert equipment > 0
    assert parts(account) == {
        "Equipment": (equipment, 16_000),
        "Star Chart": (1_024, 2_024),
        "Steel Path": (24, 2_024),
        "Drifter Intrinsics": (1_500, 15_000),
        "Railjack Intrinsics": (6_000, 15_000),
    }
    assert account.total == equipment + 1_024 + 24 + 7_500
    assert account.uncounted == 0
    assert account.rank == 2  # 10,000 points; rank 3 needs 22,500
    assert account.to_next_rank == 22_500 - account.total
    assert account.rank_fraction == pytest.approx((account.total - 10_000) / 12_500)


def test_a_catalog_without_sources_gives_no_account_total(conn) -> None:
    """A restored import record alone must not produce empty parts."""
    install_sample_catalog(conn)
    seed_progress(conn)
    replace_profile_import_state(
        conn, ProfileImportState("2026-12-27T10:00:00Z", 0, 0, 0)
    )
    assert account_mastery(conn) is None


def test_ignored_and_inactive_records_still_count(conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_text(
        conn,
        tmp_path,
        full_profile(
            (ITEM_ALPHA, 450_000), missions=MISSIONS, skills=SKILLS
        ),
    )
    before = account_mastery(conn)
    set_progress_ignored(conn, ITEM_ALPHA, True)
    assert account_mastery(conn) == before

    install_source_catalog(
        conn, [source for source in sample_sources() if source.id != NODE]
    )
    after = account_mastery(conn)
    assert after.total == before.total
    assert after.inactive_mastery == 48
    assert parts(after)["Star Chart"] == (1_024, 2_000)


def test_ranks_above_the_catalog_maximum_count_as_the_maximum(conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_text(conn, tmp_path, full_profile(("/Lotus/Unknown", 0), skills=SKILLS))
    # Only a restored file can hold such a rank.
    upsert_progress(
        conn, UserItemProgress(item_id=ITEM_BRAVO, highest_credited_rank=1_000_000)
    )
    row = get_catalog_overview(conn, ITEM_BRAVO)
    assert parts(account_mastery(conn))["Equipment"][0] == row.max_mastery
    totals = mastery_totals(conn)
    assert totals.earned_mastery == row.max_mastery
    assert totals.remaining_mastery == totals.tracked_mastery - row.max_mastery


def test_gaps_and_assumptions_are_counted(conn, tmp_path) -> None:
    install_source_catalog(conn)
    import_text(
        conn,
        tmp_path,
        full_profile(
            ("/Lotus/Unknown", 5),
            missions=(mission("SolNode999"), {"Tag": "Broken"}),
            skills={"LPS_PILOTING": 99},
        ),
    )
    account = account_mastery(conn)
    assert account.uncounted == 4
    assert account.gilded_items == 0

    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True),
        policy=overview_policy(epsilon),
    )
    # Restored progress the catalog does not know is a gap as well.
    upsert_progress(conn, UserItemProgress(item_id="de:Ghost", highest_credited_rank=3))
    upsert_progress(conn, UserItemProgress(item_id="de:Owned", owned=True))
    conn.execute(
        "INSERT INTO user_source_progress (source_id, level, updated_at) "
        "VALUES ('de:Gone', 1, '2026-08-26T00:00:00Z')"
    )
    account = account_mastery(conn)
    assert account.uncounted == 6
    assert account.gilded_items == 1


def test_source_groups_order_and_scope(conn) -> None:
    install_source_catalog(
        conn, [*sample_sources(), make_source("SolNode3", name="Apollo", group="Lua")]
    )
    groups = source_groups(source_overview(conn))
    assert [(group.label, [row.name for row in group.rows]) for group in groups] == [
        ("Earth", ["Gaia", "Venus Junction"]),  # not the relay without Mastery
        ("Eris", ["Sedna Junction"]),
        ("Lua", ["Apollo"]),
        ("Drifter Intrinsics", ["Riding"]),
        ("Railjack Intrinsics", ["Piloting"]),
    ]
    assert groups[0].remaining_mastery == 2 * (24 + 1_000)
    assert groups[-1].rows[0].source_id == PILOTING
    assert groups[-1].rows[0].kind is MasterySourceKind.INTRINSIC

    # An inactive source stays only while it holds credited Mastery.
    conn.execute(
        "INSERT INTO user_source_progress (source_id, level, updated_at) "
        "VALUES (?, 1, '2026-08-26T00:00:00Z')",
        (NODE,),
    )
    conn.execute("UPDATE mastery_sources SET is_active = 0 WHERE group_name != 'Eris'")
    groups = source_groups(source_overview(conn))
    assert [group.label for group in groups] == ["Earth", "Eris"]
    assert [row.source_id for row in groups[0].rows] == [NODE]
    # It has nothing left to earn, although its Steel Path was never done.
    assert groups[0].active_rows == ()
    assert groups[0].remaining_mastery == 0
