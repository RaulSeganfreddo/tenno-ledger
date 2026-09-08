"""Item Details dialog: view and edit one item's personal progress.

The dialog shows domain values and reports validation failures returned
by the db layer; it never implements Mastery rules itself.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

from tenno_ledger import db as database
from tenno_ledger.models import UserItemProgress

_UNRESOLVED_MAX_RANK = 99
_RANK_UNLOCK_POLICY_TEXT = {
    "none": "",
    "gilded": " · gilding gates Mastery credit",
}
_RANK_UNLOCK_TEXT = {
    "fixed": "",
    "forma_plus_two": " · ranks above 30 need two Forma each",
}


class ItemDetailsDialog(QDialog):
    """Modal editor for one item's personal progress."""

    def __init__(self, connection, item_id: str, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._item_id = item_id
        row = database.get_catalog_overview(connection, item_id)
        self._row = row
        self._policy = database.overview_policy(row) if row is not None else None

        self.setWindowTitle("Item Details")
        self.setMinimumWidth(460)

        self._title_label = QLabel()
        self._title_label.setWordWrap(True)
        title_font = self._title_label.font()
        title_font.setPointSize(title_font.pointSize() + 3)
        title_font.setBold(True)
        self._title_label.setFont(title_font)
        self._id_label = QLabel()
        self._id_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._policy_label = QLabel()
        self._policy_label.setWordWrap(True)
        self._warning_label = QLabel()
        self._warning_label.setWordWrap(True)
        self._error_label = QLabel()
        self._error_label.setWordWrap(True)
        self._error_label.hide()

        self._rank = QSpinBox()
        self._owned = QCheckBox("Owned")
        self._crafted = QCheckBox("Crafted")
        self._gilded = QCheckBox("Gilded")
        self._forma = QSpinBox()
        self._priority = QSpinBox()
        self._priority.setRange(0, 99)
        self._priority.setSpecialValueText("none")
        self._ignored = QCheckBox("Ignored (hide from normal tracking)")
        self._notes = QPlainTextEdit()
        self._notes.setMaximumHeight(90)

        form = QFormLayout()
        form.addRow("Highest credited rank", self._rank)
        form.addRow(self._owned)
        form.addRow(self._crafted)
        form.addRow(self._gilded)
        form.addRow("Forma count", self._forma)
        form.addRow("Priority", self._priority)
        form.addRow(self._ignored)
        form.addRow("Notes", self._notes)
        group = QGroupBox("Personal progress")
        group.setLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self._title_label)
        layout.addWidget(self._id_label)
        layout.addWidget(self._policy_label)
        layout.addWidget(self._warning_label)
        layout.addWidget(self._error_label)
        layout.addWidget(group)
        layout.addWidget(buttons)

        self._configure_fields()
        self._populate()

    def _configure_fields(self) -> None:
        row = self._row
        if row is None:
            self._warning_label.setText(
                f"No catalog or progress record exists for {self._item_id!r}."
            )
            self._policy_label.setText("Nothing can be edited.")
            return
        policy = self._policy
        self._title_label.setText(row.name)
        self._id_label.setText(row.item_id)
        if policy is None:
            self._policy_label.setText(
                "No catalog policy available."
            )
            self._warning_label.setText(
                "This item is not in the current catalog. Progress is saved "
                "but cannot be validated until the item resolves."
            )
            self._rank.setRange(0, _UNRESOLVED_MAX_RANK)
            self._forma.setRange(0, 99)
            return
        if policy.kind.value == "none":
            self._policy_label.setText(
                "This catalog entry is not counted for Mastery."
            )
            self._rank.setEnabled(False)
            self._rank.setRange(0, 0)
            self._gilded.setEnabled(False)
            self._forma.setEnabled(False)
            return
        self._rank.setRange(0, policy.max_rank)
        self._forma.setRange(0, 99)
        credit_text = _RANK_UNLOCK_POLICY_TEXT.get(policy.credit_gate.value, "")
        unlock_text = _RANK_UNLOCK_TEXT.get(policy.rank_unlock.value, "")
        self._policy_label.setText(
            f"Counted · {policy.points_per_rank} Mastery per rank · "
            f"max rank {policy.max_rank}{credit_text}{unlock_text}"
        )

    def _populate(self) -> None:
        row = self._row
        if row is None:
            return
        self._rank.setValue(row.highest_credited_rank)
        self._owned.setChecked(row.owned)
        self._crafted.setChecked(row.crafted)
        self._gilded.setChecked(row.gilded)
        self._forma.setValue(row.forma_count)
        self._priority.setValue(row.priority if row.priority is not None else 0)
        self._ignored.setChecked(row.ignored)
        self._notes.setPlainText(row.notes if row.notes is not None else "")

    def _save(self) -> None:
        priority = None if self._priority.value() == 0 else self._priority.value()
        notes = self._notes.toPlainText().strip() or None
        progress = UserItemProgress(
            item_id=self._item_id,
            highest_credited_rank=self._rank.value(),
            owned=self._owned.isChecked(),
            crafted=self._crafted.isChecked(),
            gilded=self._gilded.isChecked(),
            forma_count=self._forma.value(),
            priority=priority,
            ignored=self._ignored.isChecked(),
            notes=notes,
        )
        try:
            database.upsert_progress(
                self._connection,
                progress,
                policy=self._policy,
                catalog_item=database.hint_catalog_item(self._row),
            )
        except database.ProgressValidationError as exc:
            self._error_label.setText(str(exc))
            self._error_label.show()
            return
        self.accept()
