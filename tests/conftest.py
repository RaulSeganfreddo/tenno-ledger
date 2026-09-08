from importlib.resources import files as resource_files
from pathlib import Path

import pytest

from tenno_ledger.db import apply_migrations, connect

MIGRATIONS_DIR = Path(str(resource_files("tenno_ledger.migrations")))


@pytest.fixture
def conn(tmp_path: Path):
    """A connection to a fresh, fully migrated database."""
    connection = connect(tmp_path / "data.db")
    apply_migrations(connection, MIGRATIONS_DIR, tmp_path / "backups")
    yield connection
    connection.close()
