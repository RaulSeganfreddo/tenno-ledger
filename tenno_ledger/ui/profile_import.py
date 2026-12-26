"""Warframe profile import: file choice, preview, and confirmation.

Text taken from the file is untrusted. It is only ever shown through
plain-text widgets, never through message boxes or rich-text labels.
"""

import sqlite3
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from tenno_ledger.db import DatabaseError, ProgressValidationError
from tenno_ledger.services import profile_import

_COLUMNS = ("Item", "Category", "Current rank", "New rank", "Also set")
_NOT_CHANGED = "No data was changed."


def import_warframe_profile(connection, backups_dir: Path, parent=None) -> bool:
    """Ask for a saved profile, preview it, and import after confirmation."""
    path_text, _ = QFileDialog.getOpenFileName(
        parent,
        "Import Warframe profile",
        QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation
        ),
        "Saved profile (*.json *.html *.htm *.txt);;All files (*)",
    )
    if not path_text:
        return False
    try:
        profile = profile_import.parse_profile(
            profile_import.read_profile_file(Path(path_text))
        )
        plan = profile_import.plan_import(connection, profile)
    except (OSError, sqlite3.Error, profile_import.ProfileImportError) as exc:
        QMessageBox.critical(
            parent,
            "Import failed",
            f"The profile could not be read.\n\n{exc}\n\n{_NOT_CHANGED}",
        )
        return False
    if ProfileImportDialog(plan, parent).exec() != QDialog.DialogCode.Accepted:
        return False
    try:
        result = profile_import.apply_import(connection, plan, backups_dir)
    except (
        OSError,
        sqlite3.Error,
        DatabaseError,
        ProgressValidationError,
        profile_import.ProfileImportError,
    ) as exc:
        QMessageBox.critical(
            parent,
            "Import failed",
            f"The profile could not be imported.\n\n{exc}\n\n{_NOT_CHANGED}",
        )
        return False
    QMessageBox.information(
        parent,
        "Import",
        f"Raised the credited rank of {result.raised:,} item(s).\n\n"
        f"A backup was saved before the import:\n{result.backup_path}",
    )
    return True


class ProfileImportDialog(QDialog):
    """Preview of an import; accepting it confirms the write."""

    def __init__(self, plan: profile_import.ImportPlan, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import Warframe profile")
        self.resize(760, 560)

        self._summary = _plain_label(_summary_text(plan))
        self._table = QTableWidget(len(plan.changes), len(_COLUMNS))
        self._table.setHorizontalHeaderLabels(_COLUMNS)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for number, change in enumerate(plan.changes):
            values = (
                change.row.name,
                change.row.category or "",
                str(change.row.highest_credited_rank),
                f"{change.new_rank} / {change.row.max_rank}",
                _also_set_text(change),
            )
            for column, value in enumerate(values):
                self._table.setItem(number, column, QTableWidgetItem(value))

        layout = QVBoxLayout(self)
        layout.addWidget(self._summary)
        layout.addWidget(self._table, 1)

        self._not_imported = QPlainTextEdit()
        self._not_imported.setReadOnly(True)
        self._not_imported.setMaximumHeight(90)
        skipped = plan.unmatched + plan.unsupported
        self._not_imported.setPlainText("\n".join(skipped))
        if skipped:
            layout.addWidget(
                _plain_label(
                    f"Not imported, because the installed catalog cannot "
                    f"describe them ({len(skipped):,}):"
                )
            )
            layout.addWidget(self._not_imported)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self._import_button = buttons.addButton(
            "Import", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self._import_button.setEnabled(bool(plan.changes))
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def _plain_label(text: str) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    return label


def _summary_text(plan: profile_import.ImportPlan) -> str:
    if plan.changes:
        lines = [f"{len(plan.changes):,} item(s) will get a higher credited rank."]
    else:
        lines = ["There is nothing to import: no credited rank would go up."]
    if plan.unchanged:
        lines.append(f"{plan.unchanged:,} already match the profile.")
    if plan.kept_higher:
        lines.append(
            f"{plan.kept_higher:,} keep your higher rank; an import never "
            f"lowers one."
        )
    if plan.not_counted:
        lines.append(f"{plan.not_counted:,} do not award Mastery.")
    if plan.unreadable:
        lines.append(f"{plan.unreadable:,} entries could not be read.")
    if any(change.assumes_gilded for change in plan.changes):
        lines.append(
            "Items that need gilding are assumed to be gilded. Correct them in "
            "Item Details if they are not."
        )
    lines.append(
        "Owned, notes, priority, and ignored items stay as they are: the "
        "profile does not say which items you still have. A database backup is "
        "created first."
    )
    return "\n".join(lines)


def _also_set_text(change: profile_import.RankChange) -> str:
    parts = []
    if change.assumes_gilded:
        parts.append("gilded")
    if change.raises_forma:
        parts.append(f"at least {change.forma_count} Forma")
    return ", ".join(parts)
