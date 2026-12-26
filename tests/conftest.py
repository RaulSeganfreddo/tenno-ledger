import os

# GUI tests run headless; set before any Qt import or QApplication creation.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from importlib.resources import files as resource_files  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from tenno_ledger.db import apply_migrations, connect  # noqa: E402

MIGRATIONS_DIR = Path(str(resource_files("tenno_ledger.migrations")))


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    """Keep QSettings of every test in its own directory.

    Qt resolves the settings path once per process, so changing
    XDG_CONFIG_HOME alone would not separate tests, and a widget that
    saves a preference could write to the developer's real configuration.
    """
    from PySide6.QtCore import QSettings

    QSettings.setPath(
        QSettings.Format.NativeFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )


@pytest.fixture
def conn(tmp_path: Path):
    """A connection to a fresh, fully migrated database."""
    connection = connect(tmp_path / "data.db")
    apply_migrations(connection, MIGRATIONS_DIR, tmp_path / "backups")
    yield connection
    connection.close()


@pytest.fixture
def qt_config_env(tmp_path, monkeypatch):
    """Isolate Qt XDG paths and application identity for one test.

    QSettings and QStandardPaths honor these environment variables, so
    GUI tests never touch the real ~/.config, ~/.local/share, or state.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from tenno_ledger.config import set_application_identity

    set_application_identity()
    yield
