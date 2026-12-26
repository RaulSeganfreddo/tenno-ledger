import json
from importlib.resources import files as resource_files
from pathlib import Path

import pytest

from tenno_ledger.db import apply_migrations, connect, list_progress, upsert_progress
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    RankUnlock,
    SourceReference,
    UserItemProgress,
)
from tenno_ledger.services import backup as backup_module
from tenno_ledger.services.backup import (
    ExportParseError,
    RestorePreview,
    export_progress,
    parse_export,
    preview_restore,
    restore_progress,
)
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize

MIGRATIONS_DIR = Path(str(resource_files("tenno_ledger.migrations")))

POLICY_STANDARD = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
)
ITEM_X = "de:/Lotus/Items/X"
ITEM_Y = "de:/Lotus/Items/Y"
GHOST = "ghost:unknown"


def catalog_item(item_id: str, name: str, category: str) -> CatalogItem:
    return CatalogItem(
        id=item_id,
        name=name,
        category=category,
        mastery_policy=POLICY_STANDARD,
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", item_id),),
        provenance={"name": SourceReference("de", item_id)},
    )


def install_sample_catalog(conn) -> None:
    source = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )
    snapshot = build_snapshot(
        [
            catalog_item(ITEM_X, "Alpha", "primary"),
            catalog_item(ITEM_Y, "Bravo", "warframe"),
        ],
        [source],
        generated_at="2026-08-26T12:00:00Z",
    )
    install_bundled_catalog(conn, snapshot_text=serialize(snapshot))


def fresh_database(path: Path, backups_dir: Path):
    """A migrated, thread-owned connection to a brand-new database."""
    connection = connect(path)
    apply_migrations(connection, MIGRATIONS_DIR, backups_dir)
    return connection


def all_rows(conn) -> list[tuple]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM user_item_progress ORDER BY item_id"
        ).fetchall()
    ]


def valid_item_payload() -> dict:
    return {
        "item_id": GHOST,
        "highest_credited_rank": 40,
        "owned": True,
        "crafted": False,
        "gilded": True,
        "forma_count": 2,
        "priority": 1,
        "ignored": False,
        "notes": "note",
        "updated_at": "2026-08-26T00:00:00Z",
        "identity_hint": {"name": "Ghost", "category": "warframe"},
    }


def export_payload(items: list | None = None) -> dict:
    return {
        "schema_version": 1,
        "app": "tenno-ledger",
        "exported_at": "2026-08-26T00:00:00Z",
        "items": [valid_item_payload()] if items is None else items,
    }


def test_export_restore_round_trip(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_X,
            highest_credited_rank=15,
            owned=True,
            crafted=True,
            forma_count=1,
            priority=2,
            notes="forma once",
        ),
        policy=POLICY_STANDARD,
        catalog_item=catalog_item(ITEM_X, "Alpha", "primary"),
    )
    upsert_progress(conn, UserItemProgress(item_id=GHOST, highest_credited_rank=40))
    conn.execute(
        "UPDATE user_item_progress SET last_known_name = 'Ghost', "
        "last_known_category = 'warframe' WHERE item_id = ?",
        (GHOST,),
    )
    baseline = all_rows(conn)

    text = export_progress(conn)
    parsed = parse_export(text)
    assert [item.progress.item_id for item in parsed] == [ITEM_X, GHOST]

    source_ghost_updated = conn.execute(
        "SELECT updated_at FROM user_item_progress WHERE item_id = ?", (GHOST,)
    ).fetchone()["updated_at"]

    target_conn = fresh_database(tmp_path / "target.db", tmp_path / "target-backups")
    try:
        result = restore_progress(target_conn, text, tmp_path / "restore-backups")
        assert result.total == 2
        assert result.known == 0  # the target has no catalog installed
        assert result.unresolved == 2
        assert all_rows(target_conn) == baseline
        ghost_row = target_conn.execute(
            "SELECT last_known_name, last_known_category, updated_at "
            "FROM user_item_progress WHERE item_id = ?",
            (GHOST,),
        ).fetchone()
        assert ghost_row["last_known_name"] == "Ghost"
        assert ghost_row["last_known_category"] == "warframe"
        # Restore preserves the exported timestamp instead of re-stamping it.
        assert ghost_row["updated_at"] == source_ghost_updated
    finally:
        target_conn.close()


def test_export_is_deterministic(conn, monkeypatch) -> None:
    install_sample_catalog(conn)
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    monkeypatch.setattr(backup_module, "utc_now", lambda: "2026-08-26T00:00:00Z")
    assert export_progress(conn) == export_progress(conn)


def test_export_identity_hints_prefer_catalog_names(conn) -> None:
    install_sample_catalog(conn)
    upsert_progress(
        conn,
        UserItemProgress(item_id=ITEM_X, owned=True),
        policy=POLICY_STANDARD,
        catalog_item=catalog_item(ITEM_X, "Alpha", "primary"),
    )
    upsert_progress(conn, UserItemProgress(item_id=GHOST, owned=True))
    conn.execute(
        "UPDATE user_item_progress SET last_known_name = 'Old Ghost' "
        "WHERE item_id = ?",
        (GHOST,),
    )
    payload = json.loads(export_progress(conn))
    by_id = {item["item_id"]: item for item in payload["items"]}
    assert by_id[ITEM_X]["identity_hint"] == {
        "name": "Alpha",
        "category": "primary",
    }
    assert by_id[GHOST]["identity_hint"] == {
        "name": "Old Ghost",
        "category": None,
    }


def test_preview_restore_counts_known_and_unresolved(conn) -> None:
    install_sample_catalog(conn)
    assert preview_restore(conn, json.dumps(export_payload())) == RestorePreview(
        total=1, known=0, unresolved=1
    )
    payload = export_payload()
    payload["items"][0]["item_id"] = ITEM_X
    payload["items"][0]["identity_hint"] = {
        "name": "Alpha",
        "category": "primary",
    }
    assert preview_restore(conn, json.dumps(payload)) == RestorePreview(
        total=1, known=1, unresolved=0
    )


def test_restore_replaces_existing_progress(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    upsert_progress(conn, UserItemProgress(item_id=GHOST, owned=True))
    payload = export_payload(
        [
            {
                "item_id": ITEM_Y,
                "highest_credited_rank": 5,
                "owned": True,
                "crafted": True,
                "gilded": False,
                "forma_count": 0,
                "priority": None,
                "ignored": False,
                "notes": None,
                "updated_at": "2026-08-26T00:00:00Z",
                "identity_hint": {"name": "Bravo", "category": "warframe"},
            }
        ]
    )
    result = restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert result.total == 1
    assert result.known == 1
    assert [row.item_id for row in list_progress(conn)] == [ITEM_Y]
    assert result.backup_path.exists()


def test_restore_keeps_catalog_and_snapshot_metadata(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    before_items = [
        tuple(row)
        for row in conn.execute("SELECT * FROM catalog_items ORDER BY id")
    ]
    before_snapshots = conn.execute(
        "SELECT sha256 FROM catalog_snapshots"
    ).fetchall()
    restore_progress(conn, json.dumps(export_payload()), tmp_path / "backups")
    after_items = [
        tuple(row)
        for row in conn.execute("SELECT * FROM catalog_items ORDER BY id")
    ]
    after_snapshots = conn.execute(
        "SELECT sha256 FROM catalog_snapshots"
    ).fetchall()
    assert after_items == before_items
    assert after_snapshots == before_snapshots


def test_cancelled_restore_leaves_state_unchanged(conn, tmp_path) -> None:
    install_sample_catalog(conn)
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    baseline = all_rows(conn)
    preview = preview_restore(conn, json.dumps(export_payload()))
    assert preview == RestorePreview(total=1, known=0, unresolved=1)
    assert all_rows(conn) == baseline
    assert list((tmp_path / "restore-backups").glob("*.db")) == []


def test_invalid_json_rejected(conn, tmp_path) -> None:
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    baseline = all_rows(conn)
    with pytest.raises(ExportParseError, match="not valid JSON"):
        restore_progress(conn, "{broken", tmp_path / "restore-backups")
    assert all_rows(conn) == baseline
    assert list((tmp_path / "restore-backups").glob("*.db")) == []


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.__setitem__("schema_version", 2), "schema_version"),
        (lambda p: p.__setitem__("app", "other-app"), "app"),
        (lambda p: p.__setitem__("exported_at", "yesterday"), "exported_at"),
        (lambda p: p.__setitem__("items", {}), "items"),
        (lambda p: p["items"].append(p["items"][0]), "duplicate item_id"),
        (lambda p: p["items"][0].__setitem__("item_id", ""), "item_id"),
        (
            lambda p: p["items"][0].__setitem__("highest_credited_rank", -1),
            "highest_credited_rank",
        ),
        (lambda p: p["items"][0].__setitem__("owned", "yes"), "owned"),
        (lambda p: p["items"][0].__setitem__("forma_count", 1.5), "forma_count"),
        (lambda p: p["items"][0].__setitem__("priority", "high"), "priority"),
        (lambda p: p["items"][0].__setitem__("notes", "\ud800"), "valid Unicode"),
        (
            lambda p: p["items"][0]["identity_hint"].__setitem__("name", "\udfff"),
            "valid Unicode",
        ),
        # Numbers no real export contains would overflow the interface.
        (
            lambda p: p["items"][0].__setitem__("highest_credited_rank", 2**31),
            "highest_credited_rank is out of range",
        ),
        (
            lambda p: p["items"][0].__setitem__("forma_count", 2**63),
            "forma_count is out of range",
        ),
        (
            lambda p: p["items"][0].__setitem__("priority", -(2**63)),
            "priority is out of range",
        ),
        (lambda p: p["items"][0].__setitem__("notes", 42), "notes"),
        (
            lambda p: p["items"][0].__setitem__("updated_at", "2026-08-26"),
            "updated_at",
        ),
        (lambda p: p["items"][0].__setitem__("identity_hint", []), "identity_hint"),
        (
            lambda p: p["items"][0]["identity_hint"].__setitem__("name", 7),
            "identity_hint",
        ),
    ],
)
def test_invalid_exports_fail_before_any_write(
    conn, tmp_path, mutate, message: str
) -> None:
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    baseline = all_rows(conn)
    payload = export_payload()
    mutate(payload)
    with pytest.raises(ExportParseError, match=message):
        restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert all_rows(conn) == baseline
    assert list((tmp_path / "restore-backups").glob("*.db")) == []


@pytest.mark.parametrize("text", ["[" * 200_000, "9" * 5_000, '{"a": NaN'])
def test_extreme_json_is_an_ordinary_parse_error(conn, tmp_path, text) -> None:
    with pytest.raises(ExportParseError):
        restore_progress(conn, text, tmp_path / "restore-backups")
