import sqlite3
from importlib.resources import files as resource_files
from pathlib import Path

import pytest

from tenno_ledger.db import MigrationError, apply_migrations, connect

MIGRATIONS_DIR = Path(str(resource_files("tenno_ledger.migrations")))


def _table_names(connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row["name"] for row in rows}


def _backup_count(directory: Path) -> int:
    return len(list(directory.glob("*.db")))


def test_fresh_database_migrates_to_the_latest_schema(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        backups = tmp_path / "backups"
        applied = apply_migrations(connection, MIGRATIONS_DIR, backups)
        assert applied == [1, 2, 3]
        assert _table_names(connection) == {
            "schema_migrations",
            "catalog_snapshots",
            "catalog_items",
            "catalog_external_ids",
            "user_item_progress",
            "mastery_sources",
            "mastery_source_external_ids",
            "user_source_progress",
            "profile_import_state",
        }
        row = connection.execute(
            "SELECT version, applied_at FROM schema_migrations"
        ).fetchone()
        assert row["version"] == 1
        assert row["applied_at"].endswith("Z")
        assert _backup_count(backups) == 1
    finally:
        connection.close()


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        backups = tmp_path / "backups"
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == [1, 2, 3]
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == []
        assert _backup_count(backups) == 1
    finally:
        connection.close()


def test_failed_migration_leaves_last_working_schema(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        first_backups = tmp_path / "backups"
        apply_migrations(connection, MIGRATIONS_DIR, first_backups)
        broken_dir = tmp_path / "broken-migrations"
        broken_dir.mkdir()
        for name in (
            "001_initial.sql",
            "002_mastery_sources.sql",
            "003_source_marks.sql",
        ):
            (broken_dir / name).write_text(
                (MIGRATIONS_DIR / name).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        (broken_dir / "004_broken.sql").write_text(
            "BEGIN IMMEDIATE;\nCREATE TABLE boom (\nCOMMIT;\n"
        )
        second_backups = tmp_path / "backups-2"
        with pytest.raises(MigrationError, match="migration 4"):
            apply_migrations(connection, broken_dir, second_backups)
        rows = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in rows] == [1, 2, 3]
        assert _backup_count(second_backups) == 1
        # The database remains usable on the last working schema.
        connection.execute(
            "INSERT INTO user_item_progress (item_id, updated_at) "
            "VALUES ('x', '2026-08-26T00:00:00Z')"
        )
        assert "boom" not in _table_names(connection)
    finally:
        connection.close()


def test_database_with_tables_but_no_migrations_rejected(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute("CREATE TABLE stray (id INTEGER)")
        with pytest.raises(MigrationError, match="no schema_migrations"):
            apply_migrations(connection, MIGRATIONS_DIR, tmp_path / "backups")
    finally:
        connection.close()


def _migrations_up_to_1(tmp_path: Path) -> Path:
    directory = tmp_path / "migrations-001"
    directory.mkdir()
    (directory / "001_initial.sql").write_text(
        (MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return directory


def _seed_v1_database(connection) -> None:
    connection.execute(
        "INSERT INTO user_item_progress (item_id, highest_credited_rank, "
        "owned, notes, updated_at) "
        "VALUES ('de:x', 30, 1, 'keep', '2026-08-26T00:00:00Z')"
    )
    connection.execute(
        "INSERT INTO catalog_items (id, name, category, mastery_kind, "
        "max_rank, points_per_rank, credit_gate, rank_unlock, "
        "is_mastery_counted, is_modular, provenance_json, is_active, "
        "first_seen_snapshot, last_seen_snapshot, updated_at) VALUES "
        "('de:x', 'X', 'weapon', 'per_rank', 30, 100, 'none', 'fixed', 1, 0, "
        "'{}', 1, 'two', 'two', '2026-08-26T00:00:00Z')"
    )
    connection.executemany(
        "INSERT INTO catalog_snapshots VALUES "
        "(?, ?, '2026-08-26T00:00:00Z', '2026-08-26T00:00:00Z', '[]')",
        [("one", 1), ("two", 2)],
    )


def _dump(connection, table: str) -> list[tuple]:
    return [
        tuple(row)
        for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1")
    ]


def test_upgrade_to_2_keeps_data_and_forgets_version_2_snapshots(
    tmp_path: Path,
) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        apply_migrations(
            connection, _migrations_up_to_1(tmp_path), tmp_path / "backups"
        )
        _seed_v1_database(connection)
        progress = _dump(connection, "user_item_progress")
        items = _dump(connection, "catalog_items")

        backups = tmp_path / "backups-2"
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == [2, 3]

        assert _dump(connection, "user_item_progress") == progress
        assert _dump(connection, "catalog_items") == items
        assert [row[0] for row in _dump(connection, "catalog_snapshots")] == ["one"]
        assert _dump(connection, "mastery_sources") == []
    finally:
        connection.close()
    backup = connect(next(backups.glob("*.db")))
    try:
        assert "mastery_sources" not in _table_names(backup)
        assert [row[0] for row in _dump(backup, "catalog_snapshots")] == [
            "one",
            "two",
        ]
    finally:
        backup.close()


def test_failed_migration_2_rolls_back_completely(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        directory = _migrations_up_to_1(tmp_path)
        apply_migrations(connection, directory, tmp_path / "backups")
        _seed_v1_database(connection)
        script = (MIGRATIONS_DIR / "002_mastery_sources.sql").read_text(
            encoding="utf-8"
        )
        # Fails after the tables were created and the record deleted.
        (directory / "002_mastery_sources.sql").write_text(
            script.replace("INSERT INTO schema_migrations", "INSERT INTO nowhere"),
            encoding="utf-8",
        )
        tables = _table_names(connection)
        with pytest.raises(MigrationError, match="migration 2"):
            apply_migrations(connection, directory, tmp_path / "backups-2")
        assert _table_names(connection) == tables
        assert [row[0] for row in _dump(connection, "catalog_snapshots")] == [
            "one",
            "two",
        ]
        assert [row[0] for row in _dump(connection, "schema_migrations")] == [1]
        assert _backup_count(tmp_path / "backups-2") == 1
    finally:
        connection.close()


def _migrations_up_to_2(tmp_path: Path) -> Path:
    directory = tmp_path / "migrations-002"
    directory.mkdir()
    for name in ("001_initial.sql", "002_mastery_sources.sql"):
        (directory / name).write_text(
            (MIGRATIONS_DIR / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    return directory


def _seed_source_rows(connection) -> None:
    connection.executemany(
        "INSERT INTO user_source_progress VALUES "
        "(?, ?, ?, ?, ?, '2026-08-26T00:00:00Z')",
        [
            ("de:a", 1, 1, "A", "node"),
            ("de:b", 4, 0, None, None),
        ],
    )


def test_upgrade_to_3_counts_existing_progress_as_confirmed(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        apply_migrations(
            connection, _migrations_up_to_2(tmp_path), tmp_path / "backups"
        )
        _seed_source_rows(connection)
        before = _dump(connection, "user_source_progress")

        backups = tmp_path / "backups-2"
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == [3]

        assert _dump(connection, "user_source_progress") == [
            (*row, 0, 0) for row in before
        ]
    finally:
        connection.close()
    backup = connect(next(backups.glob("*.db")))
    try:
        assert _dump(backup, "user_source_progress") == before
    finally:
        backup.close()


@pytest.mark.parametrize(
    "column", ["marked_level = -1", "marked_steel_path = 2"]
)
def test_marks_are_bounded_by_the_schema(tmp_path: Path, column: str) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        apply_migrations(connection, MIGRATIONS_DIR, tmp_path / "backups")
        connection.execute(
            "INSERT INTO user_source_progress (source_id, updated_at) "
            "VALUES ('de:a', '2026-08-26T00:00:00Z')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(f"UPDATE user_source_progress SET {column}")
    finally:
        connection.close()


def test_failed_migration_3_rolls_back_completely(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        directory = _migrations_up_to_2(tmp_path)
        apply_migrations(connection, directory, tmp_path / "backups")
        _seed_source_rows(connection)
        before = _dump(connection, "user_source_progress")
        script = (MIGRATIONS_DIR / "003_source_marks.sql").read_text(
            encoding="utf-8"
        )
        # Fails after both columns were added.
        (directory / "003_source_marks.sql").write_text(
            script.replace("INSERT INTO schema_migrations", "INSERT INTO nowhere"),
            encoding="utf-8",
        )
        with pytest.raises(MigrationError, match="migration 3"):
            apply_migrations(connection, directory, tmp_path / "backups-2")
        assert _dump(connection, "user_source_progress") == before
        assert [row[0] for row in _dump(connection, "schema_migrations")] == [1, 2]
        assert _backup_count(tmp_path / "backups-2") == 1
    finally:
        connection.close()


def test_upgrade_straight_from_version_1(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        apply_migrations(
            connection, _migrations_up_to_1(tmp_path), tmp_path / "backups"
        )
        _seed_v1_database(connection)
        progress = _dump(connection, "user_item_progress")
        backups = tmp_path / "backups-2"
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == [2, 3]
        assert _dump(connection, "user_item_progress") == progress
        assert _backup_count(backups) == 1
    finally:
        connection.close()
