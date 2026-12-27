"""Settings page: theme, data paths, import/export/restore, catalog info.

The export and restore helpers are module functions so the main-window
menu can reuse them; all dialogs stay modal and every failure leaves the
existing personal state unchanged.
"""

import sqlite3
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.services import backup
from tenno_ledger.ui import theme
from tenno_ledger.ui.profile_import import import_warframe_profile
from tenno_ledger.ui.widgets import literal


def export_personal_state(connection, start_dir: Path, parent=None) -> bool:
    """Ask for a JSON target and write the personal state export."""
    today = date.today().isoformat()
    suggested = start_dir / f"tenno-ledger-export-{today}.json"
    path_text, _ = QFileDialog.getSaveFileName(
        parent,
        "Export personal state",
        str(suggested),
        "JSON files (*.json)",
    )
    if not path_text:
        return False
    try:
        text = backup.export_progress(connection)
        Path(path_text).write_text(text, encoding="utf-8")
    except OSError as exc:
        QMessageBox.critical(
            parent,
            "Export failed",
            literal(f"The personal state could not be written.\n\n{exc}"),
        )
        return False
    QMessageBox.information(
        parent, "Export", f"Personal state exported to {path_text}."
    )
    return True


def restore_personal_state(
    connection, backups_dir: Path, start_dir: Path, parent=None
) -> bool:
    """Ask for an export file, preview it, and restore after confirmation."""
    path_text, _ = QFileDialog.getOpenFileName(
        parent,
        "Restore personal state",
        str(start_dir),
        "JSON files (*.json)",
    )
    if not path_text:
        return False
    try:
        text = Path(path_text).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        QMessageBox.critical(
            parent,
            "Restore failed",
            literal(f"The file could not be read.\n\n{exc}"),
        )
        return False
    try:
        preview = backup.preview_restore(connection, text)
    except backup.ExportParseError as exc:
        QMessageBox.critical(
            parent,
            "Restore failed",
            literal(
                "The file is not a valid personal-state export. "
                f"No data was changed.\n\n{exc}"
            ),
        )
        return False
    except sqlite3.Error as exc:
        QMessageBox.critical(
            parent,
            "Restore failed",
            literal(f"The database could not be read. No data was changed.\n\n{exc}"),
        )
        return False
    answer = QMessageBox.question(
        parent,
        "Restore personal state",
        _restore_question(preview),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    if answer != QMessageBox.StandardButton.Yes:
        return False
    try:
        result = backup.restore_progress(connection, text, backups_dir)
    except (backup.BackupError, OSError, sqlite3.Error) as exc:
        QMessageBox.critical(
            parent,
            "Restore failed",
            literal(f"Your existing personal state was not changed.\n\n{exc}"),
        )
        return False
    QMessageBox.information(
        parent,
        "Restore",
        f"Restored {result.total} item(s): {result.known} known, "
        f"{result.unresolved} unresolved.\n"
        f"{_restored_sources(result)}\n\n"
        f"A backup was saved before the restore:\n{result.backup_path}",
    )
    return True


def _restore_question(preview: backup.RestorePreview) -> str:
    items = (
        f"The file contains {preview.total} item(s): "
        f"{preview.known} known and {preview.unresolved} unresolved."
    )
    if preview.sources is None:
        replaced = "All current equipment progress will be replaced."
        other = (
            "The file is from an older version and holds no Star Chart, "
            "Junction, or Intrinsic data: that progress and the record of "
            "your last profile import are kept."
        )
    else:
        replaced = "All current personal progress will be replaced."
        other = (
            f"It also contains {preview.sources} Star Chart, Junction, and "
            f"Intrinsic record(s): {preview.sources - preview.unresolved_sources} "
            f"known and {preview.unresolved_sources} unresolved.\n"
        )
        if preview.profile_imported_at is None:
            other += (
                "It records no profile import, so your current record of one "
                "is removed."
            )
        else:
            # The date part of a timestamp that parsing already checked.
            other += (
                "Your record of the last profile import is replaced by the "
                f"one of {preview.profile_imported_at[:10]}."
            )
    return (
        f"{replaced}\n\n{items}\n{other}\n\n"
        "A database backup is created before the restore. Continue?"
    )


def _restored_sources(result: backup.RestoreResult) -> str:
    if result.sources is None:
        return (
            "Star Chart, Junction, and Intrinsic progress was kept: the file "
            "holds none."
        )
    return (
        f"Restored {result.sources} Star Chart, Junction, and Intrinsic "
        f"record(s): {result.sources - result.unresolved_sources} known, "
        f"{result.unresolved_sources} unresolved."
    )


def _selectable_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
    )
    return label


class SettingsPage(QWidget):
    """Minimal settings: appearance, paths, import/export, catalog info."""

    progress_changed = Signal()

    def __init__(self, connection, data_dir: Path, backups_dir: Path, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._data_dir = Path(data_dir)
        self._backups_dir = Path(backups_dir)

        self._theme_combo = QComboBox()
        for label, mode in (("Dark", theme.MODE_DARK), ("Light", theme.MODE_LIGHT)):
            self._theme_combo.addItem(label, mode)
        self._theme_combo.setCurrentIndex(
            self._theme_combo.findData(theme.read_mode())
        )
        self._theme_combo.currentIndexChanged.connect(self._theme_changed)

        appearance_group = QGroupBox("Appearance")
        appearance_layout = QHBoxLayout(appearance_group)
        appearance_layout.addWidget(QLabel("Theme"))
        appearance_layout.addWidget(self._theme_combo)
        appearance_layout.addStretch(1)

        self._data_dir_label = _selectable_label()
        self._backups_dir_label = _selectable_label()
        data_group = QGroupBox("Data")
        data_layout = QVBoxLayout(data_group)
        data_layout.addWidget(QLabel("Data directory"))
        data_layout.addWidget(self._data_dir_label)
        data_layout.addWidget(QLabel("Backups directory"))
        data_layout.addWidget(self._backups_dir_label)
        open_button = QPushButton("Open data folder")
        open_button.clicked.connect(self._open_data_folder)
        data_layout.addWidget(open_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self._catalog_items_label = _selectable_label()
        self._snapshot_label = _selectable_label()
        catalog_group = QGroupBox("Catalog")
        catalog_layout = QVBoxLayout(catalog_group)
        catalog_layout.addWidget(QLabel("Installed catalog"))
        catalog_layout.addWidget(self._catalog_items_label)
        catalog_layout.addWidget(self._snapshot_label)

        import_button = QPushButton("Import Warframe profile…")
        import_button.clicked.connect(self._import_profile)
        export_button = QPushButton("Export personal state…")
        export_button.clicked.connect(self._export)
        restore_button = QPushButton("Restore personal state…")
        restore_button.clicked.connect(self._restore)
        maintenance_layout = QHBoxLayout()
        maintenance_layout.addWidget(import_button)
        maintenance_layout.addWidget(export_button)
        maintenance_layout.addWidget(restore_button)
        maintenance_layout.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 20, 28, 20)
        layout.setSpacing(14)
        layout.addWidget(appearance_group)
        layout.addWidget(data_group)
        layout.addWidget(catalog_group)
        layout.addLayout(maintenance_layout)
        layout.addStretch(1)

    def refresh(self) -> None:
        self._data_dir_label.setText(str(self._data_dir))
        self._backups_dir_label.setText(str(self._backups_dir))
        totals = database.mastery_totals(self._connection)
        self._catalog_items_label.setText(
            f"{totals.catalog_items} items ({totals.tracked_items} "
            f"Mastery-counted)"
        )
        snapshot = database.latest_snapshot(self._connection)
        if snapshot is None:
            self._snapshot_label.setText("no snapshot installed")
        else:
            self._snapshot_label.setText(
                f"snapshot {snapshot['sha256'][:12]} · "
                f"generated {snapshot['generated_at']} · "
                f"applied {snapshot['applied_at']}"
            )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def _theme_changed(self) -> None:
        mode = self._theme_combo.currentData()
        theme.write_mode(mode)
        app = QApplication.instance()
        if app is not None:
            theme.apply_mode(app, mode)

    def _open_data_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._data_dir)))

    def _export(self) -> None:
        export_personal_state(self._connection, self._data_dir, self)

    def _restore(self) -> None:
        if restore_personal_state(
            self._connection, self._backups_dir, self._data_dir, self
        ):
            self.refresh()
            self.progress_changed.emit()

    def _import_profile(self) -> None:
        if import_warframe_profile(self._connection, self._backups_dir, self):
            self.refresh()
            self.progress_changed.emit()
