"""Tests for application bootstrap and the CLI entry point."""

from pathlib import Path

import pytest

from tenno_ledger import app as app_module
from tenno_ledger.app import StartupError, bootstrap, parse_args
from tenno_ledger.services import catalog as catalog_service
from tenno_ledger.services.catalog import InvalidSnapshotError
from tenno_ledger.snapshot import deserialize_snapshot


def bundled_item_count() -> int:
    """How many items the shipped snapshot contains.

    Reads the resource directly so a test can point the installer at a
    missing path without changing the expected count.
    """
    import importlib.resources

    resource = importlib.resources.files("tenno_ledger").joinpath(
        "resources/catalog-v1.json"
    )
    return len(deserialize_snapshot(resource.read_text(encoding="utf-8")).items)


def test_parse_args_version_exits_cleanly() -> None:
    with pytest.raises(SystemExit) as excinfo:
        parse_args(["--version"])
    assert excinfo.value.code == 0


def test_bootstrap_installs_bundled_catalog(tmp_path: Path) -> None:
    result = bootstrap(tmp_path / "data", tmp_path / "backups")
    try:
        assert result.catalog_warning is None
        count = result.connection.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        assert count == bundled_item_count()
        snapshots = result.connection.execute(
            "SELECT COUNT(*) AS n FROM catalog_snapshots"
        ).fetchone()["n"]
        assert snapshots == 1
        # Re-bootstrapping the same directories is a no-op.
        again = bootstrap(tmp_path / "data", tmp_path / "backups")
        assert again.catalog_warning is None
    finally:
        result.connection.close()
        if "again" in locals():
            again.connection.close()


def test_bootstrap_fails_when_no_valid_catalog_can_be_installed(
    tmp_path: Path, monkeypatch
) -> None:
    def broken_install(connection, *, snapshot_text=None):
        raise InvalidSnapshotError("boom")

    monkeypatch.setattr(app_module, "install_bundled_catalog", broken_install)
    with pytest.raises(StartupError, match="no valid"):
        bootstrap(tmp_path / "data", tmp_path / "backups")


def test_bootstrap_keeps_existing_catalog_and_warns(
    tmp_path: Path, monkeypatch
) -> None:
    first = bootstrap(tmp_path / "data", tmp_path / "backups")
    first.connection.close()

    def broken_install(connection, *, snapshot_text=None):
        raise InvalidSnapshotError("boom")

    monkeypatch.setattr(app_module, "install_bundled_catalog", broken_install)
    second = bootstrap(tmp_path / "data", tmp_path / "backups")
    try:
        assert second.catalog_warning is not None
        assert "could not be installed" in second.catalog_warning
        count = second.connection.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        assert count == bundled_item_count()
        progress_count = second.connection.execute(
            "SELECT COUNT(*) AS n FROM user_item_progress"
        ).fetchone()["n"]
        assert progress_count == 0
    finally:
        second.connection.close()


def test_bootstrap_reports_recoverable_error_when_snapshot_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """A missing generated snapshot is a startup error, never a traceback."""
    monkeypatch.setattr(
        catalog_service, "BUNDLED_SNAPSHOT_PATH", "resources/does-not-exist.json"
    )
    with pytest.raises(StartupError, match="no valid catalog"):
        bootstrap(tmp_path / "data", tmp_path / "backups")


def test_bootstrap_warns_when_snapshot_missing_but_catalog_exists(
    tmp_path: Path, monkeypatch
) -> None:
    first = bootstrap(tmp_path / "data", tmp_path / "backups")
    first.connection.close()
    monkeypatch.setattr(
        catalog_service, "BUNDLED_SNAPSHOT_PATH", "resources/does-not-exist.json"
    )
    second = bootstrap(tmp_path / "data", tmp_path / "backups")
    try:
        assert second.catalog_warning is not None
        count = second.connection.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        assert count == bundled_item_count()
    finally:
        second.connection.close()
