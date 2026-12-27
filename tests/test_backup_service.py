import json
from importlib.resources import files as resource_files
from pathlib import Path

import pytest

from tenno_ledger.db import (
    ProfileImportState,
    apply_migrations,
    connect,
    credited_source_mastery,
    get_profile_import_state,
    list_progress,
    upsert_progress,
)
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

from source_helpers import (
    JUNCTION,
    NODE,
    PILOTING,
    install_source_catalog,
    personal_rows,
    record_import,
    seed_source_progress,
    set_stored,
    source_progress,
    stored_values,
)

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
    assert [item.progress.item_id for item in parsed.items] == [ITEM_X, GHOST]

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
        (lambda p: p.__setitem__("schema_version", 3), "schema_version"),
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


# --- version 2: sources and the profile import record ------------------------


def source_payload(**values) -> dict:
    return {
        "source_id": "de:Gone",
        "level": 1,
        "steel_path": True,
        "updated_at": "2026-08-26T00:00:00Z",
        "identity_hint": {"name": "Gone", "kind": "node"},
        **values,
    }


def version_2_payload(sources: list | None = None, state=None) -> dict:
    payload = export_payload()
    payload["schema_version"] = 2
    payload["sources"] = [source_payload()] if sources is None else sources
    payload["profile_import"] = state
    return payload


STATE = {
    "imported_at": "2026-08-26T00:00:00Z",
    "unmatched_items": 1,
    "unmatched_sources": 2,
    "unreadable": 3,
}


def test_version_2_round_trip(conn, tmp_path) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)  # includes a source no catalog knows
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    baseline = personal_rows(conn)

    text = export_progress(conn)
    payload = json.loads(text)
    assert payload["schema_version"] == 2
    assert [row["source_id"] for row in payload["sources"]] == [
        "de:Gone",
        PILOTING,
        NODE,
    ]
    assert payload["sources"][1]["identity_hint"] == {
        "name": "Piloting",
        "kind": "intrinsic",
    }
    assert payload["profile_import"] == {
        "imported_at": "2026-08-26T00:00:00Z",
        "unmatched_items": 2,
        "unmatched_sources": 3,
        "unreadable": 4,
    }

    conn.execute("DELETE FROM user_item_progress")
    conn.execute("UPDATE user_source_progress SET level = 0, steel_path = 0")
    conn.execute("DELETE FROM profile_import_state")
    preview = preview_restore(conn, text)
    assert (preview.sources, preview.unresolved_sources) == (3, 1)
    assert preview.profile_imported_at == "2026-08-26T00:00:00Z"
    result = restore_progress(conn, text, tmp_path / "restore-backups")
    assert (result.sources, result.unresolved_sources) == (3, 1)
    assert personal_rows(conn) == baseline


def test_version_2_replaces_sources_and_removes_the_record(
    conn, tmp_path
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    restore_progress(
        conn, json.dumps(version_2_payload([])), tmp_path / "restore-backups"
    )
    assert personal_rows(conn)["user_source_progress"] == []
    assert get_profile_import_state(conn) is None
    restore_progress(
        conn,
        json.dumps(version_2_payload(state=STATE)),
        tmp_path / "restore-backups",
    )
    assert get_profile_import_state(conn) == ProfileImportState(
        "2026-08-26T00:00:00Z", 1, 2, 3
    )


def test_version_1_keeps_source_data(conn, tmp_path) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    before = personal_rows(conn)
    text = json.dumps(export_payload())
    assert preview_restore(conn, text).sources is None
    assert restore_progress(conn, text, tmp_path / "restore-backups").sources is None
    after = personal_rows(conn)
    assert after["user_source_progress"] == before["user_source_progress"]
    assert after["profile_import_state"] == before["profile_import_state"]
    assert [row[0] for row in after["user_item_progress"]] == [GHOST]


def set_source(**values):
    return lambda payload: payload["sources"][0].update(values)


def set_state(value):
    return lambda payload: payload.__setitem__("profile_import", value)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.pop("sources"), "sources"),
        (lambda p: p.pop("profile_import"), "profile_import is missing"),
        (lambda p: p.__setitem__("sources", [1]), "must be an object"),
        (lambda p: p["sources"].append(p["sources"][0]), "duplicate source_id"),
        (set_source(source_id=""), "source_id"),
        (set_source(level=-1), "level"),
        (set_source(level=True), "level"),
        (set_source(level=10**6 + 1), "level is out of range"),
        (set_source(level=0), "steel_path needs a completed level"),
        (set_source(steel_path=1), "steel_path"),
        (set_source(updated_at="yesterday"), "updated_at"),
        (set_source(identity_hint=[]), "identity_hint"),
        (set_source(identity_hint={"kind": 7}), "identity_hint"),
        (set_source(source_id="\ud800"), "valid Unicode"),
        (set_state([]), "object or null"),
        (set_state({**STATE, "imported_at": "now"}), "imported_at"),
        (set_state({**STATE, "unreadable": -1}), "unreadable"),
        (set_state({**STATE, "unmatched_items": 10**9}), "out of range"),
        (set_state({"imported_at": STATE["imported_at"]}), "unmatched_items"),
    ],
)
def test_invalid_source_data_fails_before_any_write(
    conn, tmp_path, mutate, message: str
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    before = personal_rows(conn)
    payload = version_2_payload(state=STATE)
    mutate(payload)
    with pytest.raises(ExportParseError, match=message):
        restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert personal_rows(conn) == before
    assert list((tmp_path / "restore-backups").glob("*.db")) == []


def test_steel_path_on_a_known_intrinsic_fails_before_any_write(
    conn, tmp_path
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    before = personal_rows(conn)
    payload = version_2_payload()
    set_source(source_id=PILOTING, level=2, steel_path=True)(payload)
    with pytest.raises(ExportParseError, match="no Steel Path"):
        restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert personal_rows(conn) == before
    assert list((tmp_path / "restore-backups").glob("*.db")) == []


def test_a_level_above_the_catalog_maximum_is_still_restored(
    conn, tmp_path
) -> None:
    """A backup stays restorable when the catalog changes after it."""
    install_source_catalog(conn)
    payload = version_2_payload()
    set_source(source_id=PILOTING, level=99, steel_path=False)(payload)
    restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert source_progress(conn) == {PILOTING: (99, 0)}
    assert credited_source_mastery(conn) == 10 * 1500  # what the catalog allows


def test_a_file_with_more_records_than_sqlite_parameters_restores(
    conn, tmp_path
) -> None:
    install_source_catalog(conn)
    payload = version_2_payload()
    template = payload["sources"][0]
    payload["sources"] = [
        {**template, "source_id": f"de:Unknown{number}"} for number in range(250_001)
    ]
    preview = preview_restore(conn, json.dumps(payload))
    assert preview.sources == preview.unresolved_sources == 250_001


def test_failed_restore_of_the_sources_rolls_back_the_items(
    conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    upsert_progress(conn, UserItemProgress(item_id=ITEM_X, owned=True))
    before = personal_rows(conn)

    def fail(*args):
        raise RuntimeError("disk full")

    monkeypatch.setattr(backup_module, "replace_profile_import_state", fail)
    with pytest.raises(RuntimeError):
        restore_progress(
            conn, json.dumps(version_2_payload()), tmp_path / "restore-backups"
        )
    assert personal_rows(conn) == before


# --- marks made by hand ------------------------------------------------------


def test_marks_round_trip(conn, tmp_path) -> None:
    install_source_catalog(conn)
    record_import(conn)
    set_stored(conn, NODE, 1, 0, 0, 1)
    set_stored(conn, PILOTING, 4, 0, 6, 0)
    set_stored(conn, JUNCTION, 0, 0, 1, 1)
    baseline = personal_rows(conn)
    text = export_progress(conn)
    assert {
        row["source_id"]: (row["marked_level"], row["marked_steel_path"])
        for row in json.loads(text)["sources"]
    } == {NODE: (0, True), PILOTING: (6, False), JUNCTION: (1, True)}
    conn.execute("DELETE FROM user_source_progress")
    restore_progress(conn, text, tmp_path / "restore-backups")
    # The identity hints are the catalog names that the export added.
    restored = stored_values(conn)
    assert restored == {
        NODE: (1, 0, 0, 1),
        PILOTING: (4, 0, 6, 0),
        JUNCTION: (0, 0, 1, 1),
    }
    assert personal_rows(conn)["profile_import_state"] == (
        baseline["profile_import_state"]
    )


def test_version_2_without_marks_restores_none(conn, tmp_path) -> None:
    install_source_catalog(conn)
    record_import(conn)
    set_stored(conn, NODE, 0, 0, 1, 0)
    payload = version_2_payload([source_payload(source_id=PILOTING, steel_path=False)])
    restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert stored_values(conn) == {PILOTING: (1, 0, 0, 0)}


def test_version_1_keeps_marks(conn, tmp_path) -> None:
    install_source_catalog(conn)
    set_stored(conn, NODE, 0, 0, 1, 1)
    before = personal_rows(conn)["user_source_progress"]
    restore_progress(conn, json.dumps(export_payload()), tmp_path / "restore-backups")
    assert personal_rows(conn)["user_source_progress"] == before


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"level": 4, "marked_level": 4}, (4, 0, 0, 0)),
        ({"level": 4, "marked_level": 2}, (4, 0, 0, 0)),
        ({"level": 1, "steel_path": True, "marked_steel_path": True}, (1, 1, 0, 0)),
        ({"level": 1, "marked_level": 3}, (1, 0, 3, 0)),
        ({"level": 0, "marked_level": 1, "marked_steel_path": True}, (0, 0, 1, 1)),
    ],
)
def test_redundant_marks_are_dropped(conn, tmp_path, values, expected) -> None:
    payload = version_2_payload(
        [source_payload(**{"steel_path": False, **values})]
    )
    restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert stored_values(conn) == {"de:Gone": expected}


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"marked_level": -1}, "marked_level"),
        ({"marked_level": True}, "marked_level"),
        ({"marked_level": None}, "marked_level"),
        ({"marked_level": 10**6 + 1}, "marked_level is out of range"),
        ({"marked_steel_path": 1}, "marked_steel_path"),
        (
            {"level": 0, "steel_path": False, "marked_steel_path": True},
            "needs a completed or marked level",
        ),
        (
            {"source_id": PILOTING, "steel_path": False, "marked_steel_path": True},
            "no Steel Path",
        ),
    ],
)
def test_invalid_marks_fail_before_any_write(
    conn, tmp_path, values, message: str
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    before = personal_rows(conn)
    payload = version_2_payload([source_payload(**values)])
    with pytest.raises(ExportParseError, match=message):
        restore_progress(conn, json.dumps(payload), tmp_path / "restore-backups")
    assert personal_rows(conn) == before
    assert list((tmp_path / "restore-backups").glob("*.db")) == []
