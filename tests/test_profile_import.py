"""Tests for the Warframe profile import service.

Every profile here is synthetic: no real account data is checked in.
"""

import html
import json
import sqlite3

import pytest

from tenno_ledger import db as database
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services import profile_import
from tenno_ledger.services.profile_import import (
    ParsedProfile,
    ProfileImportError,
    ProfileParseError,
    apply_import,
    parse_profile,
    plan_import,
    read_profile_file,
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
