"""Application identity, XDG paths, and logging setup.

Path resolution follows docs/architecture.md: application identity is
`tenno-ledger`, data lives under the Qt application data directory, and
logs live under the XDG state directory with UTC timestamps.
"""

import logging
import os
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QStandardPaths

APP_DISPLAY_NAME = "Tenno Ledger"
APP_NAME = "tenno-ledger"
APP_VERSION = "0.0.0"

_LOGGING_CONFIGURED = False


def set_application_identity() -> None:
    """Set the Qt application identity used by QSettings and QStandardPaths."""
    QCoreApplication.setOrganizationName(APP_NAME)
    QCoreApplication.setApplicationName(APP_NAME)
    QCoreApplication.setApplicationVersion(APP_VERSION)


def data_dir() -> Path:
    """The application data directory (contains the database and backups)."""
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppDataLocation
    )
    if not location:
        raise RuntimeError(
            "cannot resolve the application data directory; "
            "call set_application_identity() first"
        )
    return Path(location)


def state_dir() -> Path:
    """The XDG state directory for this application (contains the log)."""
    base = Path(os.environ["XDG_STATE_HOME"]) if os.environ.get("XDG_STATE_HOME") else (
        Path.home() / ".local" / "state"
    )
    return base / APP_NAME


def db_path() -> Path:
    return data_dir() / "data.db"


def backups_dir() -> Path:
    return data_dir() / "backups"


def log_path() -> Path:
    return state_dir() / f"{APP_NAME}.log"


def configure_logging() -> None:
    """Attach a UTC file handler to the root logger, once per process."""
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return
    target = log_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )
    formatter.converter = _utc  # type: ignore[attr-defined]
    handler = logging.FileHandler(target, encoding="utf-8")
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    _LOGGING_CONFIGURED = True


def _utc(*args):
    return time.gmtime(*args)
