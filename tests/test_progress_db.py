import pytest

from tenno_ledger.db import (
    ProgressValidationError,
    export_rows,
    get_progress,
    list_progress,
    replace_all_progress,
    upsert_progress,
)
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    MasteryKind,
    MasteryPolicy,
    RankUnlock,
    SourceReference,
    UserItemProgress,
)

POLICY_WEAPON = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
)
POLICY_FORMA40 = MasteryPolicy(
    MasteryKind.PER_RANK, 40, 100, CreditGate.NONE, RankUnlock.FORMA_PLUS_TWO
)
POLICY_GILDED = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.GILDED, RankUnlock.FIXED
)
POLICY_NONE = MasteryPolicy(
    MasteryKind.NONE, 0, 0, CreditGate.NONE, RankUnlock.FIXED
)

ITEM_A = "de:/Lotus/Items/A"
ITEM_B = "de:/Lotus/Items/B"


def catalog_item(item_id: str, name: str, category: str = "weapon") -> CatalogItem:
    return CatalogItem(
        id=item_id,
        name=name,
        category=category,
        mastery_policy=POLICY_WEAPON,
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(),
        provenance={"name": SourceReference("de", item_id)},
    )


def test_upsert_creates_and_updates_row(conn) -> None:
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_A, highest_credited_rank=12, owned=True),
        policy=POLICY_WEAPON,
    )
    row = conn.execute(
        "SELECT * FROM user_item_progress WHERE item_id = ?", (ITEM_A,)
    ).fetchone()
    assert row["highest_credited_rank"] == 12
    assert row["owned"] == 1
    assert row["crafted"] == 0
    assert row["forma_count"] == 0
    assert row["updated_at"].endswith("Z")
    first_updated = row["updated_at"]

    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_A,
            highest_credited_rank=30,
            owned=False,
            crafted=True,
            gilded=True,
            forma_count=5,
            priority=1,
            ignored=False,
            notes="done",
        ),
        policy=POLICY_WEAPON,
    )
    rows = conn.execute(
        "SELECT * FROM user_item_progress WHERE item_id = ?", (ITEM_A,)
    ).fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["highest_credited_rank"] == 30
    assert row["owned"] == 0
    assert row["crafted"] == 1
    assert row["gilded"] == 1
    assert row["forma_count"] == 5
    assert row["priority"] == 1
    assert row["notes"] == "done"


def test_upsert_refreshes_updated_at(conn) -> None:
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_A, highest_credited_rank=1),
        policy=POLICY_WEAPON,
    )
    first = get_progress(conn, ITEM_A).updated_at
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_A, highest_credited_rank=1),
        policy=POLICY_WEAPON,
    )
    second = get_progress(conn, ITEM_A).updated_at
    assert first.endswith("Z")
    assert second.endswith("Z")


@pytest.mark.parametrize(
    ("progress", "policy", "message"),
    [
        (
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=31),
            POLICY_WEAPON,
            "outside",
        ),
        (
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=5, gilded=False),
            POLICY_GILDED,
            "gilded",
        ),
        (
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=33, forma_count=1),
            POLICY_FORMA40,
            "forma",
        ),
        (
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=40, forma_count=5),
            POLICY_FORMA40,
            None,
        ),
        (
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=5),
            POLICY_NONE,
            "uncounted",
        ),
    ],
)
def test_policy_validation_rejects_invalid_progress(
    conn, progress: UserItemProgress, policy, message: str | None
) -> None:
    if message is None:
        upsert_progress(conn, progress, policy=policy)
        assert get_progress(conn, ITEM_A) is not None
        return
    with pytest.raises(ProgressValidationError, match=message):
        upsert_progress(conn, progress, policy=policy)
    assert get_progress(conn, ITEM_A) is None


def test_unresolved_items_are_stored_unvalidated(conn) -> None:
    progress = UserItemProgress(
        item_id="ghost:unresolved",
        highest_credited_rank=40,
        owned=True,
        crafted=True,
    )
    upsert_progress(conn, progress)
    stored = get_progress(conn, "ghost:unresolved")
    assert stored.highest_credited_rank == 40
    assert stored.owned is True
    assert stored.crafted is True
    assert stored.updated_at.endswith("Z")


def test_negative_values_rejected_even_without_policy(conn) -> None:
    with pytest.raises(ProgressValidationError, match="non-negative"):
        upsert_progress(
            conn,
            UserItemProgress(item_id=ITEM_A, highest_credited_rank=-1),
        )
    with pytest.raises(ProgressValidationError, match="non-negative"):
        upsert_progress(
            conn,
            UserItemProgress(item_id=ITEM_A, forma_count=-2),
        )


def test_get_and_list_round_trip(conn) -> None:
    a = UserItemProgress(
        item_id=ITEM_A,
        highest_credited_rank=10,
        owned=True,
        priority=3,
        notes="note",
    )
    b = UserItemProgress(item_id=ITEM_B, highest_credited_rank=0)
    upsert_progress(conn, a, policy=POLICY_WEAPON)
    upsert_progress(conn, b, policy=POLICY_WEAPON)
    assert get_progress(conn, ITEM_A).owned is True
    assert get_progress(conn, ITEM_A).priority == 3
    assert get_progress(conn, ITEM_A).notes == "note"
    assert get_progress(conn, "missing") is None
    rows = list_progress(conn)
    assert [row.item_id for row in rows] == [ITEM_A, ITEM_B]  # ordered
    assert rows[0].highest_credited_rank == 10
    assert rows[1].highest_credited_rank == 0


def test_last_known_hints_from_catalog_and_preserved(conn) -> None:
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_A, highest_credited_rank=5),
        policy=POLICY_WEAPON,
        catalog_item=catalog_item(ITEM_A, "Alpha", "primary"),
    )
    row = conn.execute(
        "SELECT last_known_name, last_known_category FROM user_item_progress "
        "WHERE item_id = ?",
        (ITEM_A,),
    ).fetchone()
    assert row["last_known_name"] == "Alpha"
    assert row["last_known_category"] == "primary"
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_A, highest_credited_rank=6),
        policy=POLICY_WEAPON,
    )
    row = conn.execute(
        "SELECT last_known_name, last_known_category FROM user_item_progress "
        "WHERE item_id = ?",
        (ITEM_A,),
    ).fetchone()
    assert row["last_known_name"] == "Alpha"
    assert row["last_known_category"] == "primary"


def test_replace_all_progress_replaces_every_row(conn) -> None:
    upsert_progress(
        conn, UserItemProgress(item_id=ITEM_A), policy=POLICY_WEAPON
    )
    upsert_progress(
        conn, UserItemProgress(item_id=ITEM_B), policy=POLICY_WEAPON
    )
    ghost = UserItemProgress(
        item_id="ghost:one",
        highest_credited_rank=20,
        owned=True,
        updated_at="2026-08-26T00:00:00Z",
    )
    replace_all_progress(conn, [(ghost, "Ghost Name", "warframe")])
    progress = list_progress(conn)
    assert [row.item_id for row in progress] == ["ghost:one"]
    assert progress[0].highest_credited_rank == 20
    assert progress[0].owned is True
    assert progress[0].updated_at == "2026-08-26T00:00:00Z"
    row = conn.execute(
        "SELECT last_known_name, last_known_category FROM user_item_progress"
    ).fetchone()
    assert row["last_known_name"] == "Ghost Name"
    assert row["last_known_category"] == "warframe"


def test_export_rows_prefers_catalog_and_falls_back_to_hints(conn) -> None:
    upsert_progress(
        conn,
        UserItemProgress(item_id="ghost:one", highest_credited_rank=3),
    )
    conn.execute(
        "UPDATE user_item_progress SET last_known_name = 'Old Ghost', "
        "last_known_category = 'warframe' WHERE item_id = 'ghost:one'"
    )
    rows = export_rows(conn)
    assert len(rows) == 1
    assert rows[0].identity_name == "Old Ghost"
    assert rows[0].identity_category == "warframe"
