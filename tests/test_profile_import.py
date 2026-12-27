"""Tests for the Warframe profile import service.

Every profile here is synthetic: no real account data is checked in.
"""

import html
import json
import sqlite3

import pytest

from tenno_ledger import db as database
from tenno_ledger.account import account_mastery
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services import profile_import
from tenno_ledger.services.profile_import import (
    NO_CATALOG_SOURCES,
    NO_INTRINSICS,
    NO_MISSIONS,
    NO_PROFILE_RECORD,
    ParsedProfile,
    ProfileImportError,
    ProfileParseError,
    apply_import,
    parse_profile,
    plan_import,
    read_profile_file,
)

from source_helpers import (
    FREE_NODE,
    JUNCTION,
    MOVED_JUNCTION,
    NODE,
    PILOTING,
    RIDING,
    full_profile,
    install_source_catalog,
    mission,
    personal_rows,
    record_import,
    set_stored,
    source_progress,
    stored_values,
)
from ui_helpers import (
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    install_sample_catalog,
    seed_progress,
)


def profile_json(*entries: tuple[str, int]) -> str:
    """A profile response shaped like the public endpoint's."""
    return json.dumps(
        {
            "Results": [
                {
                    "AccountId": {"$oid": "0" * 24},
                    "DisplayName": "Test <b>Tenno</b>",
                    "LoadOutInventory": {
                        "Suits": [{"ItemType": "/Lotus/Suit", "XP": 1}],
                        "XPInfo": [
                            {"ItemType": item_type, "XP": xp}
                            for item_type, xp in entries
                        ],
                    },
                }
            ],
            "Stats": {"MissionsCompleted": 1},
        }
    )


def profile(**affinity: int) -> ParsedProfile:
    ids = {
        "alpha": ITEM_ALPHA,
        "bravo": ITEM_BRAVO,
        "gamma": ITEM_GAMMA,
        "delta": ITEM_DELTA,
        "epsilon": ITEM_EPSILON,
    }
    return ParsedProfile({ids[key]: xp for key, xp in affinity.items()}, 0)


def catalog_dump(conn) -> list[tuple]:
    return [
        tuple(row)
        for table in ("catalog_items", "catalog_external_ids", "catalog_snapshots")
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")
    ]


# --- parsing ----------------------------------------------------------------

RAW = profile_json(("/Lotus/A", 900_000), ("/Lotus/B", 5))


@pytest.mark.parametrize(
    "text",
    [
        RAW,
        "\ufeff" + RAW,
        json.dumps(json.loads(RAW), indent=2),
        '{"XPInfo": [{"ItemType": "/Lotus/A", "XP": 900000},'
        ' {"ItemType": "/Lotus/B", "XP": 5}]}',
        f"\n<!-- saved --><html><head><style>a{{b:c}}</style></head>"
        f"<body><pre>{RAW}</pre></body></html>",
        f"<html><body><pre>{html.escape(RAW)}</pre></body></html>",
        "<html><body>"
        + html.escape(RAW).replace("&quot;XPInfo&quot;", "<i>&quot;XPInfo&quot;</i>")
        + "</body></html>",
        # A viewer page can carry the same data twice.
        f"<pre>{RAW}</pre><div>{RAW}</div>",
    ],
)
def test_parse_accepts_json_and_browser_saved_pages(text: str) -> None:
    parsed = parse_profile(text)
    assert parsed.affinity == {"/Lotus/A": 900_000, "/Lotus/B": 5}
    assert parsed.unreadable == 0


def test_parse_counts_unreadable_entries_and_keeps_the_highest_repeat() -> None:
    text = json.dumps(
        {
            "XPInfo": [
                {"ItemType": "/Lotus/A", "XP": 10},
                {"ItemType": "/Lotus/A", "XP": 700},
                {"ItemType": "/Lotus/A", "XP": 20},
                {"ItemType": "/Lotus/B", "XP": -1},
                {"ItemType": "/Lotus/B", "XP": True},
                {"ItemType": "/Lotus/B", "XP": "9"},
                {"ItemType": "/Lotus/B", "XP": 1.5},
                {"ItemType": "", "XP": 1},
                {"ItemType": "x" * 257, "XP": 1},
                {"ItemType": 7, "XP": 1},
                {"XP": 1},
                "text",
                None,
            ]
        }
    )
    parsed = parse_profile(text)
    assert parsed.affinity == {"/Lotus/A": 700}
    assert parsed.unreadable == 10


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Not Found",
        "<html></html>",
        "{}",
        '{"XPInfo": null}',
        '{"XPInfo": []}',
        '{"XPInfo": [{"ItemType": "/Lotus/A"}]}',
        RAW[: RAW.index("/Lotus/B")],
        '{"XPInfo": ' + "[" * 200_000,
        '{"XPInfo": [' + "9" * 5_000 + "]}",
        '{"a": {"XPInfo": [1]}, "b": {"XPInfo": [2]}}',
    ],
)
def test_parse_rejects_files_without_one_readable_list(text: str) -> None:
    with pytest.raises(ProfileParseError):
        parse_profile(text)


def test_read_refuses_oversized_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(profile_import, "MAX_PROFILE_BYTES", 10)
    path = tmp_path / "profile.json"
    path.write_bytes(b"x" * 10)
    assert read_profile_file(path) == "x" * 10
    path.write_bytes(b"x" * 11)
    with pytest.raises(ProfileParseError):
        read_profile_file(path)


# --- planning and applying --------------------------------------------------


def test_plan_classifies_every_entry_without_writing(conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)  # Alpha 30, Bravo 10, Gamma 40
    before = database.list_progress(conn)
    parsed = ParsedProfile(
        {
            ITEM_ALPHA: 450_000,  # equal
            ITEM_BRAVO: 400_000,  # rank 20, raised from 10
            ITEM_GAMMA: 512_000,  # rank 32, stored 40 wins
            ITEM_DELTA: 900_000,  # not counted
            ITEM_EPSILON: 450_000,  # gilding-gated, new row
            "/Lotus/Unknown": 1,
        },
        unreadable=2,
    )
    plan = plan_import(conn, parsed)
    assert [
        (change.row.name, change.new_rank, change.assumes_gilded, change.raises_forma)
        for change in plan.changes
    ] == [("Bravo", 20, False, False), ("Epsilon", 30, True, False)]
    assert (plan.unchanged, plan.kept_higher, plan.not_counted) == (1, 1, 1)
    assert plan.unmatched == ("/Lotus/Unknown",)
    assert plan.unsupported == ()
    assert plan.unreadable == 2
    assert database.list_progress(conn) == before


def test_apply_raises_ranks_and_keeps_every_other_field(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    database.upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_GAMMA,
            highest_credited_rank=12,
            owned=True,
            crafted=True,
            forma_count=1,
            priority=3,
            ignored=True,
            notes="keep me",
        ),
    )
    catalog_before = catalog_dump(conn)
    backups = tmp_path / "import-backups"
    result = apply_import(
        conn, plan_import(conn, profile(gamma=544_500, alpha=2_000)), backups
    )
    assert result.raised == 2
    gamma = database.get_progress(conn, ITEM_GAMMA)
    assert (gamma.highest_credited_rank, gamma.forma_count) == (33, 2)
    assert (gamma.owned, gamma.crafted, gamma.gilded) == (True, True, False)
    assert (gamma.priority, gamma.ignored, gamma.notes) == (3, True, "keep me")
    alpha = database.get_progress(conn, ITEM_ALPHA)
    assert (alpha.highest_credited_rank, alpha.owned) == (2, False)
    assert catalog_dump(conn) == catalog_before

    backup = sqlite3.connect(result.backup_path)
    assert backup.execute(
        "SELECT item_id, highest_credited_rank FROM user_item_progress"
    ).fetchall() == [(ITEM_GAMMA, 12)]
    backup.close()


def test_apply_keeps_a_larger_stored_forma_count(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    database.upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_GAMMA, highest_credited_rank=30, forma_count=9),
    )
    apply_import(conn, plan_import(conn, profile(gamma=512_000)), tmp_path / "b")
    assert database.get_progress(conn, ITEM_GAMMA).forma_count == 9


def test_importing_twice_changes_nothing_more(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    parsed = profile(alpha=450_000, gamma=900_000, epsilon=450_000)
    apply_import(conn, plan_import(conn, parsed), tmp_path / "b")
    before = database.list_progress(conn)
    second = plan_import(conn, parsed)
    assert second.changes == ()
    assert second.unchanged == 3
    with pytest.raises(ProfileImportError):
        apply_import(conn, second, tmp_path / "unused")
    assert not (tmp_path / "unused").exists()
    assert database.list_progress(conn) == before


def test_a_stale_plan_never_lowers_a_rank(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    plan = plan_import(conn, profile(alpha=200_000))  # rank 20
    database.upsert_progress(
        conn, UserItemProgress(item_id=ITEM_ALPHA, highest_credited_rank=25)
    )
    assert apply_import(conn, plan, tmp_path / "b").raised == 0
    assert database.get_progress(conn, ITEM_ALPHA).highest_credited_rank == 25


def test_failure_midway_rolls_everything_back(conn, tmp_path, monkeypatch) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    before = database.list_progress(conn)
    plan = plan_import(conn, profile(bravo=900_000, epsilon=450_000))
    real = profile_import.raise_credited_rank
    calls = []

    def fail_second(connection, row, **values):
        calls.append(row.name)
        if len(calls) == 2:
            raise sqlite3.OperationalError("disk I/O error")
        return real(connection, row, **values)

    monkeypatch.setattr(profile_import, "raise_credited_rank", fail_second)
    with pytest.raises(sqlite3.OperationalError):
        apply_import(conn, plan, tmp_path / "b")
    assert calls == ["Bravo", "Epsilon"]
    assert database.list_progress(conn) == before


def test_failed_backup_prevents_the_import(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    with pytest.raises(OSError):
        apply_import(conn, plan_import(conn, profile(alpha=450_000)), blocked)
    assert database.list_progress(conn) == []


def test_inactive_catalog_items_still_import(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    conn.execute("UPDATE catalog_items SET is_active = 0 WHERE id = ?", (ITEM_ALPHA,))
    apply_import(conn, plan_import(conn, profile(alpha=450_000)), tmp_path / "b")
    assert database.get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30


# --- sources: parsing --------------------------------------------------------

XP = ("/Lotus/A", 5)


def test_parse_reads_sources_from_the_record_and_never_from_stats() -> None:
    text = full_profile(
        XP,
        missions=(mission("SolNode1"),),
        skills={"LPS_DRIFT_RIDING": 3, "LPP_SPACE": 40, "LPP_DRIFTER": "x"},
        level=7,
    )
    for variant in (
        text,
        "\ufeff" + json.dumps(json.loads(text), indent=2),
        f"<html><body><pre>{text}</pre></body></html>",
        f"<html><pre>{html.escape(text)}</pre></html>",
        "<html>" + html.escape(text).replace(
            "&quot;Results&quot;", "<i>&quot;Results&quot;</i>"
        ),
        f"<pre>{text}</pre><div>{text}</div>",
    ):
        parsed = parse_profile(variant)
        assert parsed.sources.missions == {"SolNode1": False}
        assert parsed.sources.intrinsics == {"LPS_DRIFT_RIDING": 3}
        assert parsed.sources.unreadable == 0
        assert parsed.player_level == 7


@pytest.mark.parametrize(
    ("options", "problem"),
    [
        ({"drop": ("Missions",)}, NO_MISSIONS),
        ({"missions": {"Tag": "SolNode1"}}, NO_MISSIONS),
        ({"missions": None}, NO_MISSIONS),
        ({"drop": ("PlayerSkills",)}, NO_INTRINSICS),
        ({"skills": []}, NO_INTRINSICS),
    ],
)
def test_parse_keeps_equipment_without_readable_source_lists(
    options, problem
) -> None:
    parsed = parse_profile(full_profile(XP, **options))
    assert parsed.affinity == {"/Lotus/A": 5}
    assert parsed.sources is None
    assert parsed.sources_problem == problem


def test_parse_keeps_equipment_when_the_record_cannot_be_decoded() -> None:
    text = full_profile(XP, missions=(mission("SolNode1"),))
    truncated = text[: text.index('"Missions"')]
    two_records = json.loads(text)
    two_records["Results"].append(two_records["Results"][0])
    other = full_profile(XP, missions=(mission("SolNode2"),))
    # Different as they are, equal only once markup is removed.
    marked = full_profile(XP, missions=(mission("SolNode1<x>"),))
    for variant in (
        text + marked,
        truncated,
        '{"XPInfo": [{"ItemType": "/Lotus/A", "XP": 5}]}',
        json.dumps(two_records),
        text + other,  # two different records
    ):
        parsed = parse_profile(variant)
        assert parsed.affinity == {"/Lotus/A": 5}
        assert parsed.sources is None
        assert parsed.sources_problem == NO_PROFILE_RECORD
        assert parsed.player_level is None


def test_parse_counts_unreadable_source_entries() -> None:
    missions = (
        mission("Zero", 0),
        mission("Null", Tier=None),
        mission("Steel", Tier=1),
        mission("Repeat"),
        mission("Repeat", 3, Tier=1),
        mission("Repeat"),
        # Everything below is unreadable.
        {"Tag": "NoCount"},
        mission("Bool", True),
        mission("Negative", -1),
        mission("Float", 1.5),
        mission("Text", "1"),
        mission("Tier2", Tier=2),
        mission("Tier0", Tier=0),
        mission("TierBool", Tier=True),
        mission("ZeroCountBadTier", 0, Tier=2),
        mission(""),
        mission("x" * 257),
        {"Completes": 1, "Tag": 7},
        "text",
        None,
    )
    skills = {"A": 0, "B": -1, "C": True, "D": "3", "": 1, "x" * 257: 1}
    parsed = parse_profile(full_profile(XP, missions=missions, skills=skills))
    assert parsed.sources.missions == {
        "Null": False,
        "Steel": True,
        "Repeat": True,
    }
    assert parsed.sources.intrinsics == {"A": 0}
    assert parsed.sources.unreadable == 14 + 5


@pytest.mark.parametrize("level", [None, True, -1, "33", 1.5, 10**7])
def test_parse_ignores_an_unusable_player_level(level) -> None:
    assert parse_profile(full_profile(XP, level=level)).player_level is None


# --- sources: planning and applying -----------------------------------------


def planned(conn, *entries, **options):
    return plan_import(conn, parse_profile(full_profile(*entries, **options)))


def changes_of(plan) -> list[tuple[str, int, bool]]:
    return [
        (change.row.source_id, change.new_level, change.new_steel_path)
        for change in plan.source_changes
    ]


def test_plan_matches_aliases_and_lists_unknown_identifiers(conn) -> None:
    install_source_catalog(conn)
    before = personal_rows(conn)
    plan = planned(
        conn,
        (ITEM_ALPHA, 450_000),
        ("/Lotus/Unknown", 1),
        missions=(
            mission("SolNode1", Tier=1),
            mission("SolNode2"),  # no Mastery: known, not stored
            mission("PlutoToSednaJunction"),
            mission("ErisToSednaJunction", Tier=1),
            mission("EarthToVenusJunction"),
            mission("SolNode999"),
            mission("SolNode998", 0),  # not completed, so not reported
            mission("LPS_PILOTING"),  # an Intrinsic is not a mission
        ),
        skills={
            "LPS_PILOTING": 11,  # above the maximum: never capped
            "LPS_DRIFT_RIDING": 10,
            "LPS_UNKNOWN": 2,
            "LPS_EMPTY": 0,
            "SolNode1": 1,  # a mission is not an Intrinsic
        },
    )
    assert changes_of(plan) == [
        (NODE, 1, True),
        (JUNCTION, 1, False),
        (MOVED_JUNCTION, 1, True),
        (RIDING, 10, False),
    ]
    assert plan.unknown_sources == (
        "LPS_PILOTING",
        "LPS_UNKNOWN",
        "SolNode1",
        "SolNode999",
    )
    assert plan.state_counts == (1, 4, 1)
    assert plan.sources_skipped is None
    assert plan.offers_import
    assert personal_rows(conn) == before


def test_first_import_writes_sources_and_state(
    conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    monkeypatch.setattr(profile_import, "utc_now", lambda: "2026-09-01T00:00:00Z")
    plan = planned(
        conn,
        (ITEM_ALPHA, 450_000),
        ("/Lotus/Unknown", 1),
        missions=(mission("SolNode1"), mission("SolNode999"), {"Tag": "bad"}),
        skills={"LPS_PILOTING": 6},
    )
    result = apply_import(conn, plan, tmp_path / "b")
    assert (result.raised, result.sources_raised) == (1, 2)
    assert source_progress(conn) == {NODE: (1, 0), PILOTING: (6, 0)}
    row = conn.execute(
        "SELECT * FROM user_source_progress WHERE source_id = ?", (NODE,)
    ).fetchone()
    assert (row["last_known_name"], row["last_known_kind"]) == ("Gaia", "node")
    assert database.get_profile_import_state(conn) == database.ProfileImportState(
        "2026-09-01T00:00:00Z", 1, 1, 1
    )


def test_importing_the_same_profile_twice_changes_nothing(
    conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    times = iter(["2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"])
    monkeypatch.setattr(profile_import, "utc_now", lambda: next(times))
    options = {
        "missions": (mission("SolNode1", Tier=1), mission("SolNode999")),
        "skills": {"LPS_PILOTING": 6},
    }
    first = planned(conn, (ITEM_ALPHA, 450_000), **options)
    apply_import(conn, first, tmp_path / "b")
    before = personal_rows(conn)

    second = planned(conn, (ITEM_ALPHA, 450_000), **options)
    assert not second.offers_import
    with pytest.raises(ProfileImportError):
        apply_import(conn, second, tmp_path / "unused")
    assert not (tmp_path / "unused").exists()
    # A plan made before the first import leaves even the date alone.
    result = apply_import(conn, first, tmp_path / "b")
    assert (result.raised, result.sources_raised) == (0, 0)
    assert personal_rows(conn) == before


def test_a_change_of_counts_alone_is_imported(
    conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    times = iter(["2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"])
    monkeypatch.setattr(profile_import, "utc_now", lambda: next(times))
    apply_import(conn, planned(conn, (ITEM_ALPHA, 450_000)), tmp_path / "b")
    before = database.list_progress(conn)
    plan = planned(
        conn, (ITEM_ALPHA, 450_000), missions=(mission("SolNode999"),)
    )
    assert plan.changes == () and plan.source_changes == ()
    assert plan.offers_import
    apply_import(conn, plan, tmp_path / "b")
    assert database.get_profile_import_state(conn) == database.ProfileImportState(
        "2026-09-02T00:00:00Z", 0, 1, 0
    )
    assert database.list_progress(conn) == before


def test_a_profile_with_nothing_to_raise_still_records_the_import(
    conn, tmp_path
) -> None:
    install_source_catalog(conn)
    plan = planned(conn, ("/Lotus/Unknown", 1))
    assert plan.offers_import and not plan.changes and not plan.source_changes
    apply_import(conn, plan, tmp_path / "b")
    assert database.get_profile_import_state(conn).unmatched_items == 1


def test_an_import_never_lowers_source_progress(conn, tmp_path) -> None:
    install_source_catalog(conn)
    stale = planned(
        conn,
        XP,
        missions=(mission("SolNode1"), mission("EarthToVenusJunction")),
        skills={"LPS_PILOTING": 3, "LPS_DRIFT_RIDING": 2},
    )
    higher = planned(
        conn,
        XP,
        missions=(mission("SolNode1", Tier=1),),
        skills={"LPS_PILOTING": 8},
    )
    apply_import(conn, higher, tmp_path / "b")
    result = apply_import(conn, stale, tmp_path / "b")
    assert result.sources_raised == 2
    assert source_progress(conn) == {
        NODE: (1, 1),
        PILOTING: (8, 0),
        JUNCTION: (1, 0),
        RIDING: (2, 0),
    }
    lower = planned(
        conn, XP, missions=(mission("SolNode1"),), skills={"LPS_PILOTING": 1}
    )
    assert lower.source_changes == ()


def test_an_odd_stored_row_does_not_block_an_import(conn, tmp_path) -> None:
    """A restored level of a source unknown at the time may exceed it."""
    install_source_catalog(conn)
    conn.execute(
        "INSERT INTO user_source_progress (source_id, level, updated_at) "
        "VALUES (?, 5, '2026-08-26T00:00:00Z')",
        (NODE,),
    )
    plan = planned(conn, XP, missions=(mission("SolNode1", Tier=1),))
    apply_import(conn, plan, tmp_path / "b")
    assert source_progress(conn) == {NODE: (5, 1)}


def test_inactive_sources_still_import(conn, tmp_path) -> None:
    install_source_catalog(conn)
    conn.execute("UPDATE mastery_sources SET is_active = 0 WHERE id = ?", (NODE,))
    apply_import(
        conn, planned(conn, XP, missions=(mission("SolNode1"),)), tmp_path / "b"
    )
    assert source_progress(conn) == {NODE: (1, 0)}


@pytest.mark.parametrize(
    "writer", ["raise_source_progress", "replace_profile_import_state"]
)
def test_failure_midway_rolls_back_items_sources_and_state(
    conn, tmp_path, monkeypatch, writer: str
) -> None:
    install_source_catalog(conn)
    seed_progress(conn)
    before = personal_rows(conn)
    plan = planned(
        conn,
        (ITEM_BRAVO, 900_000),
        missions=(mission("SolNode1"),),
        skills={"LPS_PILOTING": 3},
    )

    real = getattr(profile_import, writer)

    def fail_after_writing(*args, **kwargs):
        real(*args, **kwargs)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(profile_import, writer, fail_after_writing)
    with pytest.raises(sqlite3.OperationalError):
        apply_import(conn, plan, tmp_path / "b")
    assert personal_rows(conn) == before


def test_failed_backup_prevents_a_source_import(conn, tmp_path) -> None:
    install_source_catalog(conn)
    before = personal_rows(conn)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    plan = planned(conn, XP, missions=(mission("SolNode1"),))
    with pytest.raises(OSError):
        apply_import(conn, plan, blocked)
    assert personal_rows(conn) == before


@pytest.mark.parametrize(
    ("catalog", "options", "reason"),
    [
        (install_source_catalog, {"drop": ("Missions",)}, NO_MISSIONS),
        (install_sample_catalog, {}, NO_CATALOG_SOURCES),
    ],
)
def test_equipment_only_import_keeps_source_data(
    conn, tmp_path, catalog, options, reason
) -> None:
    catalog(conn)
    conn.execute(
        "INSERT INTO user_source_progress (source_id, level, updated_at) "
        "VALUES (?, 1, '2026-08-26T00:00:00Z')",
        (NODE,),
    )
    conn.execute(
        "INSERT INTO profile_import_state VALUES "
        "(1, '2026-08-26T00:00:00Z', 2, 3, 4)"
    )
    before = personal_rows(conn)
    plan = planned(
        conn,
        (ITEM_ALPHA, 450_000),
        skills={"LPS_PILOTING": 3},
        level=30,
        **options,
    )
    assert plan.sources_skipped == reason
    assert plan.source_changes == () and plan.unknown_sources == ()
    assert not plan.changes_state and not plan.missing_mastery
    apply_import(conn, plan, tmp_path / "b")
    after = personal_rows(conn)
    assert after["user_source_progress"] == before["user_source_progress"]
    assert after["profile_import_state"] == before["profile_import_state"]
    assert database.get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30


# Stored: Alpha 30 (3,000), Bravo 10 (2,000, ignored), Gamma 40 (4,000,
# inactive), and Piloting 2 (3,000). The profile adds Bravo up to 20 (+2,000),
# a node on both paths (+48), and a Junction (+1,000): 15,048 points, rank 2.
@pytest.mark.parametrize(
    ("player_level", "missing"), [(1, False), (2, False), (3, True)]
)
def test_player_level_check(conn, player_level: int, missing: bool) -> None:
    install_source_catalog(conn)
    seed_progress(conn)
    database.set_progress_ignored(conn, ITEM_BRAVO, True)
    conn.execute("UPDATE catalog_items SET is_active = 0 WHERE id = ?", (ITEM_GAMMA,))
    conn.execute(
        "INSERT INTO user_source_progress (source_id, level, updated_at) "
        "VALUES (?, 2, '2026-08-26T00:00:00Z')",
        (PILOTING,),
    )
    assert database.credited_equipment_mastery(conn) == 9_000
    assert database.credited_source_mastery(conn) == 3_000
    plan = planned(
        conn,
        (ITEM_BRAVO, 400_000),
        missions=(
            mission("SolNode1", Tier=1),
            mission("EarthToVenusJunction"),
            mission(FREE_NODE.removeprefix("de:")),
        ),
        level=player_level,
    )
    assert profile_import._points_after(conn, plan) == 15_048
    assert plan.reached_rank == 2
    assert plan.missing_mastery is missing


# --- marks made by hand ------------------------------------------------------


def marked_catalog(conn) -> None:
    """An earlier import, so that marks are possible."""
    install_source_catalog(conn)
    record_import(conn)


def unconfirmed_of(plan) -> list[tuple[str, int, bool]]:
    return [(mark.source_id, mark.level, mark.steel_path) for mark in plan.unconfirmed]


def test_an_import_confirms_marks(conn, tmp_path) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, steel_path=True)
    database.set_source_marks(conn, PILOTING, level=4)
    points = account_mastery(conn).total
    plan = planned(
        conn,
        XP,
        missions=(mission("SolNode1", Tier=1),),
        skills={"LPS_PILOTING": 5},
    )
    assert changes_of(plan) == [(NODE, 1, True), (PILOTING, 5, False)]
    assert plan.unconfirmed == ()
    assert plan.offers_import
    result = apply_import(conn, plan, tmp_path / "b")
    assert (result.sources_raised, result.marks_removed) == (2, 0)
    assert stored_values(conn) == {NODE: (1, 1, 0, 0), PILOTING: (5, 0, 0, 0)}
    assert account_mastery(conn).total == points + 1_500
    assert account_mastery(conn).marked_sources == 0


def test_a_confirmation_that_leaves_the_total_alone_is_a_change(
    conn, tmp_path
) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, level=1)
    plan = planned(conn, XP, missions=(mission("SolNode1"),))
    assert changes_of(plan) == [(NODE, 1, False)]
    apply_import(conn, plan, tmp_path / "b")
    assert stored_values(conn) == {NODE: (1, 0, 0, 0)}
    assert database.get_profile_import_state(conn).imported_at != (
        "2026-08-26T00:00:00Z"
    )


def test_partial_confirmation_keeps_the_rest_marked(conn, tmp_path) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, steel_path=True)
    database.set_source_marks(conn, PILOTING, level=8)
    plan = planned(
        conn, XP, missions=(mission("SolNode1"),), skills={"LPS_PILOTING": 5}
    )
    assert unconfirmed_of(plan) == [(NODE, 0, True), (PILOTING, 8, False)]
    apply_import(conn, plan, tmp_path / "b")
    assert stored_values(conn) == {NODE: (1, 0, 0, 1), PILOTING: (5, 0, 8, 0)}


def test_unconfirmed_marks_are_kept_unless_asked(conn, tmp_path) -> None:
    marked_catalog(conn)
    set_stored(conn, PILOTING, 4, 0, 6, 0)
    set_stored(conn, NODE, 0, 0, 1, 1)
    set_stored(conn, "de:Gone", 0, 0, 1, 0)  # no catalog knows it
    plan = planned(conn, XP, missions=(mission("EarthToVenusJunction"),))
    assert unconfirmed_of(plan) == [
        ("de:Gone", 1, False),
        (NODE, 1, True),
        (PILOTING, 6, False),
    ]
    apply_import(conn, plan, tmp_path / "b")
    assert stored_values(conn) == {
        "de:Gone": (0, 0, 1, 0),
        NODE: (0, 0, 1, 1),
        PILOTING: (4, 0, 6, 0),
        JUNCTION: (1, 0, 0, 0),
    }

    again = planned(conn, XP, missions=(mission("EarthToVenusJunction"),))
    assert not again.offers_import
    assert again.offers(remove_unconfirmed=True)
    result = apply_import(conn, again, tmp_path / "b", remove_unconfirmed=True)
    assert result.marks_removed == 3
    assert stored_values(conn) == {PILOTING: (4, 0, 0, 0), JUNCTION: (1, 0, 0, 0)}


def test_removing_marks_can_be_the_only_change(
    conn, tmp_path, monkeypatch
) -> None:
    marked_catalog(conn)
    times = iter(["2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"])
    monkeypatch.setattr(profile_import, "utc_now", lambda: next(times))
    apply_import(conn, planned(conn, XP), tmp_path / "b")
    database.set_source_marks(conn, NODE, level=1)
    plan = planned(conn, XP)
    assert not plan.offers_import
    before = personal_rows(conn)
    with pytest.raises(ProfileImportError):
        apply_import(conn, plan, tmp_path / "unused")
    assert not (tmp_path / "unused").exists()
    assert personal_rows(conn) == before
    apply_import(conn, plan, tmp_path / "b2", remove_unconfirmed=True)
    assert stored_values(conn) == {}
    assert database.get_profile_import_state(conn).imported_at == (
        "2026-09-02T00:00:00Z"
    )
    assert len(list((tmp_path / "b2").glob("*.db"))) == 1


def test_a_file_without_sources_leaves_marks_alone(conn, tmp_path) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, level=1)
    plan = planned(conn, XP, drop=("Missions",))
    assert plan.unconfirmed == ()
    assert not plan.offers(remove_unconfirmed=False)
    with pytest.raises(ProfileImportError):
        apply_import(conn, plan, tmp_path / "b", remove_unconfirmed=True)
    assert stored_values(conn) == {NODE: (0, 0, 1, 0)}


def test_a_stale_plan_removes_only_what_it_listed(conn, tmp_path) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, level=1)
    database.set_source_marks(conn, PILOTING, level=3)
    database.set_source_marks(conn, RIDING, level=2)
    plan = planned(conn, XP)
    # Meanwhile one mark grew, one was confirmed, and one is new.
    database.set_source_marks(conn, PILOTING, level=5)
    database.set_source_marks(conn, JUNCTION, level=1)
    apply_import(
        conn, planned(conn, XP, skills={"LPS_DRIFT_RIDING": 2}), tmp_path / "b"
    )
    result = apply_import(conn, plan, tmp_path / "b", remove_unconfirmed=True)
    assert result.marks_removed == 1
    assert stored_values(conn) == {
        PILOTING: (0, 0, 5, 0),
        RIDING: (2, 0, 0, 0),
        JUNCTION: (0, 0, 1, 0),
    }


def test_removing_a_level_mark_never_leaves_a_steel_path_without_it(
    conn, tmp_path
) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, level=1)
    plan = planned(conn, XP)
    database.set_source_marks(conn, NODE, steel_path=True)
    apply_import(conn, plan, tmp_path / "b", remove_unconfirmed=True)
    assert stored_values(conn) == {}


def test_failure_while_removing_marks_rolls_back_everything(
    conn, tmp_path, monkeypatch
) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, NODE, level=1)
    database.set_source_marks(conn, PILOTING, level=3)
    before = personal_rows(conn)
    plan = planned(
        conn, (ITEM_ALPHA, 450_000), missions=(mission("EarthToVenusJunction"),)
    )
    real = profile_import.remove_source_marks

    def fail_after_writing(*args, **kwargs):
        real(*args, **kwargs)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(profile_import, "remove_source_marks", fail_after_writing)
    with pytest.raises(sqlite3.OperationalError):
        apply_import(conn, plan, tmp_path / "b", remove_unconfirmed=True)
    assert personal_rows(conn) == before


@pytest.mark.parametrize(("player_level", "missing"), [(0, False), (1, True)])
def test_player_level_check_leaves_marks_out(
    conn, player_level: int, missing: bool
) -> None:
    marked_catalog(conn)
    database.set_source_marks(conn, PILOTING, level=10)  # rank 2, if it counted
    plan = planned(conn, XP, level=player_level)
    assert plan.reached_rank == 0
    assert plan.missing_mastery is missing
