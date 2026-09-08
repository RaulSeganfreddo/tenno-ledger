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


def test_fresh_database_migrates_to_v1(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        backups = tmp_path / "backups"
        applied = apply_migrations(connection, MIGRATIONS_DIR, backups)
        assert applied == [1]
        assert _table_names(connection) == {
            "schema_migrations",
            "catalog_snapshots",
            "catalog_items",
            "catalog_external_ids",
            "user_item_progress",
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
        assert apply_migrations(connection, MIGRATIONS_DIR, backups) == [1]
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
        (broken_dir / "001_initial.sql").write_text(
            (MIGRATIONS_DIR / "001_initial.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (broken_dir / "002_broken.sql").write_text(
            "BEGIN IMMEDIATE;\nCREATE TABLE boom (\nCOMMIT;\n"
        )
        second_backups = tmp_path / "backups-2"
        with pytest.raises(MigrationError, match="migration 2"):
            apply_migrations(connection, broken_dir, second_backups)
        rows = connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [row["version"] for row in rows] == [1]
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
