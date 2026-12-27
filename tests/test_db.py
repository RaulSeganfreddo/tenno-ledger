import sqlite3
from pathlib import Path

import pytest

from tenno_ledger.db import (
    MigrationError,
    apply_migrations,
    connect,
    create_backup,
    discover_migrations,
    transaction,
)


def test_connect_configures_required_pragmas(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        connection.close()


def test_foreign_keys_are_enforced(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE child ("
            "id INTEGER PRIMARY KEY, "
            "parent_id INTEGER NOT NULL REFERENCES parent (id))"
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO child (id, parent_id) VALUES (1, 99)"
            )
    finally:
        connection.close()


def test_transaction_commits_and_rolls_back(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute("CREATE TABLE t (x INTEGER)")
        with transaction(connection):
            connection.execute("INSERT INTO t (x) VALUES (1)")
        assert connection.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
        with pytest.raises(RuntimeError, match="boom"):
            with transaction(connection):
                connection.execute("INSERT INTO t (x) VALUES (2)")
                raise RuntimeError("boom")
        assert connection.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
        assert not connection.in_transaction
    finally:
        connection.close()


def test_a_failed_commit_is_rolled_back(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.executescript(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY);"
            "CREATE TABLE child (parent_id INTEGER REFERENCES parent(id) "
            "DEFERRABLE INITIALLY DEFERRED);"
        )
        # The deferred constraint is only checked by the commit itself.
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(connection):
                connection.execute("INSERT INTO child (parent_id) VALUES (99)")
        assert not connection.in_transaction
        assert connection.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0
        with transaction(connection):
            connection.execute("INSERT INTO parent (id) VALUES (1)")
    finally:
        connection.close()


def test_create_backup_produces_independent_copy(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute("CREATE TABLE t (x INTEGER)")
        connection.execute("INSERT INTO t (x) VALUES (7)")
        backups_dir = tmp_path / "backups"
        target = create_backup(connection, backups_dir)
        assert target.suffix == ".db"
        assert target.parent == backups_dir
        check = sqlite3.connect(target)
        try:
            assert check.execute("SELECT x FROM t").fetchone()[0] == 7
        finally:
            check.close()
        connection.execute("INSERT INTO t (x) VALUES (8)")
        check = sqlite3.connect(target)
        try:
            assert check.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
        finally:
            check.close()
    finally:
        connection.close()


def test_discover_migrations_rejects_duplicate_versions(tmp_path: Path) -> None:
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "001_a.sql").write_text("-- a")
    (directory / "001_b.sql").write_text("-- b")
    with pytest.raises(MigrationError, match="duplicate"):
        discover_migrations(directory)


def test_discover_migrations_rejects_gaps(tmp_path: Path) -> None:
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "001_a.sql").write_text("-- a")
    (directory / "003_c.sql").write_text("-- c")
    with pytest.raises(MigrationError, match="contiguous"):
        discover_migrations(directory)


def test_discover_migrations_rejects_invalid_names(tmp_path: Path) -> None:
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "README.sql").write_text("-- readme")
    with pytest.raises(MigrationError, match="invalid name"):
        discover_migrations(directory)


def test_apply_migrations_rejects_unknown_applied_version(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (9, '2026-08-26T00:00:00Z')"
        )
        with pytest.raises(MigrationError, match="unknown to this build"):
            apply_migrations(connection, tmp_path / "empty", tmp_path / "backups")
    finally:
        connection.close()


def test_apply_migrations_rejects_out_of_order_applied(tmp_path: Path) -> None:
    connection = connect(tmp_path / "data.db")
    try:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (2, '2026-08-26T00:00:00Z')"
        )
        directory = tmp_path / "migrations"
        directory.mkdir()
        for version in (1, 2):
            (directory / f"00{version}_fake.sql").write_text(
                "BEGIN IMMEDIATE;\n"
                "CREATE TABLE fake_migration_%d (id INTEGER);\n"
                "INSERT INTO schema_migrations (version, applied_at) "
                "VALUES (%d, strftime('%%Y-%%m-%%dT%%H:%%M:%%SZ', 'now'));\n"
                "COMMIT;\n" % (version, version)
            )
        with pytest.raises(MigrationError, match="out of order"):
            apply_migrations(connection, directory, tmp_path / "backups")
    finally:
        connection.close()
