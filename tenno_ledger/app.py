"""Application bootstrap and entry point.

Startup order: resolve and create the data directory, open the database,
back up and apply pending migrations, and install the bundled catalog. If
the bundled catalog is invalid and no valid catalog was ever installed,
startup stops at a recoverable error screen instead of creating a partial
catalog.
"""

import argparse
import logging
import sqlite3
import sys
from dataclasses import dataclass
from importlib.resources import files as resource_files
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from tenno_ledger import config
from tenno_ledger.db import DatabaseError, apply_migrations, connect
from tenno_ledger.services.catalog import (
    CatalogError,
    install_bundled_catalog,
)
from tenno_ledger.ui import theme
from tenno_ledger.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(str(resource_files("tenno_ledger.migrations")))


class StartupError(Exception):
    """The application cannot be prepared for a normal session."""


@dataclass(frozen=True)
class BootstrapResult:
    connection: sqlite3.Connection
    catalog_warning: str | None = None


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tenno-ledger",
        description="Offline tracker for Mastery-bearing Warframe equipment.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{config.APP_DISPLAY_NAME} {config.APP_VERSION}",
    )
    return parser.parse_args(argv)


def bootstrap(data_dir: Path, backups_dir: Path) -> BootstrapResult:
    """Open the database, migrate it, and install the bundled catalog.

    Raises StartupError when no usable state exists (for example when the
    bundled snapshot is invalid and no catalog was ever installed).
    """
    data_dir = Path(data_dir)
    backups_dir = Path(backups_dir)
    connection = connect(data_dir / "data.db")
    try:
        apply_migrations(connection, MIGRATIONS_DIR, backups_dir)
        try:
            install_bundled_catalog(connection)
        except CatalogError as exc:
            has_catalog = (
                connection.execute(
                    "SELECT 1 FROM catalog_items LIMIT 1"
                ).fetchone()
                is not None
            )
            if has_catalog:
                logger.warning(
                    "bundled catalog not installed: %s; continuing with the "
                    "existing catalog",
                    exc,
                )
                return BootstrapResult(
                    connection=connection,
                    catalog_warning=(
                        "The bundled catalog could not be installed. "
                        "The previously installed catalog is still active."
                    ),
                )
            connection.close()
            raise StartupError(
                "The bundled catalog could not be installed and no valid "
                f"catalog is installed yet: {exc}"
            ) from exc
    except (DatabaseError, OSError) as exc:
        # OSError: the backup before a migration could not be written.
        connection.close()
        raise StartupError(
            "The database could not be prepared for this session: "
            f"{exc}"
        ) from exc
    except sqlite3.Error as exc:
        connection.close()
        raise StartupError(
            f"The database could not be prepared for this session: {exc}"
        ) from exc
    return BootstrapResult(connection=connection)


def main(argv: list[str] | None = None) -> int:
    parse_args(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(
        [config.APP_DISPLAY_NAME]
    )
    config.set_application_identity()
    config.configure_logging()
    theme.apply_mode(app, theme.read_mode())
    logger.info("%s %s starting", config.APP_DISPLAY_NAME, config.APP_VERSION)

    while True:
        try:
            result = bootstrap(config.data_dir(), config.backups_dir())
            break
        except StartupError as exc:
            logger.error("startup failed: %s", exc)
            choice = _show_startup_error(exc)
            if choice != "retry":
                return 1
    connection = result.connection
    window = MainWindow(
        connection,
        data_dir=config.data_dir(),
        backups_dir=config.backups_dir(),
    )
    if result.catalog_warning is not None:
        logger.warning("%s", result.catalog_warning)
        window.show_warning(result.catalog_warning)
    window.show()
    return app.exec()


def _show_startup_error(exc: Exception) -> str:
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(f"{config.APP_DISPLAY_NAME} could not start")
    box.setText("The application could not be prepared.")
    box.setInformativeText(str(exc))
    box.setDetailedText(f"{type(exc).__name__}: {exc}")
    retry = box.addButton(
        "Retry", QMessageBox.ButtonRole.ActionRole
    )
    box.addButton("Quit", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return "retry" if box.clickedButton() is retry else "quit"
