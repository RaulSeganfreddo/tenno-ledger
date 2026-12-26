"""Side panel: edit the selected item, or act on a whole selection.

Every change is saved as soon as it is made and can be undone. The panel
shows domain values and explains validation failures; the Mastery rules
themselves stay in the mastery module.
"""

import sqlite3
from dataclasses import replace

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.db import CatalogOverviewRow
from tenno_ledger.groups import ItemState, group_of, item_state, rank_fraction
from tenno_ledger.mastery import (
    RULE_FORMA_UNLOCK_CAP,
    RULE_GILDING_GATE,
    minimum_forma_count,
    progress_violations,
)
from tenno_ledger.models import CreditGate, UserItemProgress
from tenno_ledger.ui import theme
from tenno_ledger.ui.editing import ProgressEditor
from tenno_ledger.ui.images import ItemImages
from tenno_ledger.ui.widgets import (
    ItemImage,
    Meter,
    NumberField,
    literal,
    text_label,
)

_UNRESOLVED_MAX_RANK = 99
# The only fields the Mastery rules look at.
_RULE_FIELDS = frozenset({"highest_credited_rank", "gilded", "forma_count"})
# Fields edited in small steps: one undo should cover the whole edit.
_STEPPED_FIELDS = frozenset(
    {"highest_credited_rank", "forma_count", "priority", "notes"}
)
_NOTES_DELAY_MS = 700
WIDTH = 312


class ItemPanel(QFrame):
    """Edits one item; offers bulk actions for several."""

    mark_mastered_requested = Signal()
    owned_requested = Signal(bool)
    ignored_requested = Signal(bool)
    # An edit could not be saved and its item is no longer shown.
    edit_lost = Signal(str)
    # An explanation that would disappear together with its item.
    notice = Signal(str)

    def __init__(
        self, connection, editor: ProgressEditor, images: ItemImages, parent=None
    ):
        super().__init__(parent)
        self._connection = connection
        self._editor = editor
        self._row: CatalogOverviewRow | None = None
        self._loading = False
        self._saving = False
        self._shown: dict[str, object] = {}
        self.setFixedWidth(WIDTH)
        self.setAutoFillBackground(True)
        self.setBackgroundRole(self.palette().ColorRole.Base)

        self._pages = QStackedWidget()
        self._pages.addWidget(self._build_empty_page())
        self._pages.addWidget(self._build_item_page(images))
        self._pages.addWidget(self._build_selection_page())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._pages)

        self._notes_timer = QTimer(self)
        self._notes_timer.setSingleShot(True)
        self._notes_timer.setInterval(_NOTES_DELAY_MS)
        self._notes_timer.timeout.connect(self._commit)

    # --- Construction ----------------------------------------------------

    def _build_empty_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addStretch(1)
        hint = text_label(
            "Select an item to see and edit it.\n\n"
            "Hold Ctrl or Shift to select several.",
            muted=True,
            wrap=True,
        )
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)
        layout.addStretch(1)
        return page

    def _build_item_page(self, images: ItemImages) -> QWidget:
        self._image = ItemImage(images, 150)
        self._title = text_label(delta=5, weight=QFont.Weight.DemiBold, wrap=True)
        self._subtitle = text_label(muted=True, wrap=True)
        self._description = text_label(delta=-0.5, muted=True, wrap=True)
        self._warning = text_label(wrap=True)
        self._error = text_label(wrap=True)
        self._error.setForegroundRole(self.palette().ColorRole.BrightText)
        self._error.hide()

        self._rank = NumberField("Highest credited rank")
        self._meter = Meter(8)
        self._mastery = text_label(muted=True)
        self._master_button = QPushButton("Mark as mastered")
        self._master_button.setProperty(theme.PRIMARY, True)
        self._master_button.setToolTip("Ctrl+M")
        self._master_button.clicked.connect(self._request_mastered)

        self._owned = QCheckBox("Owned")
        self._crafted = QCheckBox("Crafted")
        self._gilded = QCheckBox("Gilded")
        self._ignored = QCheckBox("Ignored")
        self._ignored.setToolTip("Hide this item from normal tracking and totals")
        self._forma = NumberField("Forma", 99)
        self._priority = NumberField("Priority", 99)
        self._priority.setSpecialValueText("None")
        self._notes = QPlainTextEdit()
        self._notes.setPlaceholderText("Notes")
        self._notes.setTabChangesFocus(True)
        self._notes.setFixedHeight(92)
        self._notes.viewport().setAutoFillBackground(False)
        self._notes.installEventFilter(self)

        for spin in (self._rank, self._forma, self._priority):
            spin.valueChanged.connect(self._commit)
        for box in (self._owned, self._crafted, self._gilded, self._ignored):
            box.toggled.connect(self._commit)
        self._notes.textChanged.connect(self._notes_edited)

        rank_line = QHBoxLayout()
        self._rank_label = text_label("Highest credited rank")
        rank_line.addWidget(self._rank_label, 1)
        rank_line.addWidget(self._rank)
        flags = QFormLayout()
        flags.setContentsMargins(0, 6, 0, 0)
        flags.setVerticalSpacing(10)
        flags.addRow(self._owned, self._crafted)
        flags.addRow(self._ignored, self._gilded)
        numbers = QHBoxLayout()
        numbers.setSpacing(8)
        for name, spin in (("Forma", self._forma), ("Priority", self._priority)):
            numbers.addWidget(text_label(name))
            numbers.addWidget(spin, 1)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(self._image, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._title)
        layout.addWidget(self._subtitle)
        layout.addWidget(self._description)
        layout.addWidget(self._warning)
        layout.addSpacing(2)
        layout.addLayout(rank_line)
        layout.addWidget(self._meter)
        layout.addWidget(self._mastery)
        layout.addWidget(self._error)
        layout.addWidget(self._master_button)
        layout.addLayout(flags)
        layout.addLayout(numbers)
        layout.addWidget(self._notes)
        layout.addStretch(1)

        # Short windows scroll the form instead of squeezing it.
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page.setWidget(content)
        content.setAutoFillBackground(False)
        page.viewport().setAutoFillBackground(False)
        return page

    def _build_selection_page(self) -> QWidget:
        self._selection_title = text_label(delta=5, weight=QFont.Weight.DemiBold)
        self._selection_summary = text_label(muted=True, wrap=True)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 24, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(self._selection_title)
        layout.addWidget(self._selection_summary)
        layout.addSpacing(8)
        self._bulk_master = QPushButton("Mark as mastered")
        self._bulk_master.setProperty(theme.PRIMARY, True)
        self._bulk_master.setToolTip("Ctrl+M")
        self._bulk_master.clicked.connect(self.mark_mastered_requested)
        layout.addWidget(self._bulk_master)
        self.bulk_buttons = {"mastered": self._bulk_master}
        for key, text, signal, value in (
            ("owned", "Set as owned", self.owned_requested, True),
            ("not_owned", "Set as not owned", self.owned_requested, False),
            ("ignore", "Ignore", self.ignored_requested, True),
            ("track", "Stop ignoring", self.ignored_requested, False),
        ):
            button = QPushButton(text)
            button.clicked.connect(
                lambda _checked=False, signal=signal, value=value: signal.emit(value)
            )
            layout.addWidget(button)
            self.bulk_buttons[key] = button
        layout.addStretch(1)
        return page

    # --- Content ---------------------------------------------------------

    def show_rows(self, rows: list[CatalogOverviewRow]) -> None:
        """Show the given selection, saving what is still pending first."""
        self.flush()
        leaving = self._row
        if leaving is not None and [r.item_id for r in rows] != [leaving.item_id]:
            unsaved = self.unsaved()
            if unsaved:
                self.edit_lost.emit(unsaved)
            elif not self._error.isHidden():
                self.notice.emit(f"{leaving.name}: {self._error.text()}")
        if len(rows) == 1:
            self._show_item(rows[0])
            return
        self._row = None
        if not rows:
            self._pages.setCurrentIndex(0)
            return
        mastered = sum(item_state(row) is ItemState.MASTERED for row in rows)
        self._selection_title.setText(f"{len(rows)} items selected")
        self._selection_summary.setText(
            f"{mastered} already mastered" if mastered else "None mastered yet"
        )
        self._bulk_master.setEnabled(
            any(
                item_state(row) in (ItemState.NOT_STARTED, ItemState.IN_PROGRESS)
                for row in rows
            )
        )
        self.bulk_buttons["owned"].setEnabled(any(not r.owned for r in rows))
        self.bulk_buttons["not_owned"].setEnabled(any(r.owned for r in rows))
        self.bulk_buttons["ignore"].setVisible(any(not r.ignored for r in rows))
        self.bulk_buttons["track"].setVisible(any(r.ignored for r in rows))
        self._pages.setCurrentIndex(2)

    def _show_item(self, row: CatalogOverviewRow) -> None:
        previous = self._row
        is_new = previous is None or previous.item_id != row.item_id
        # What could not be saved yet stays in the form for another try.
        pending = {} if is_new else self._pending()
        # Set again once the form is complete: a half-filled form must
        # never be saved to the item it does not describe.
        self._row = None
        policy = database.overview_policy(row)
        state = item_state(row)
        self._loading = True
        try:
            if is_new:
                self._title.setText(row.name)
                self._title.setToolTip(literal(row.item_id))
                description = database.catalog_description(
                    self._connection, row.item_id
                )
                self._description.setText(description or "")
                self._description.setVisible(bool(description))
            if is_new or _rule_values(previous) != _rule_values(row):
                self._error.hide()
            self._image.set_row(row)
            subtitle = "Not in the current catalog"
            if not row.unresolved:
                subtitle = group_of(row).label
                if row.mastery_requirement:
                    subtitle += f" · Requires MR {row.mastery_requirement}"
            self._subtitle.setText(subtitle)
            warning = ""
            if policy is None:
                warning = (
                    "Progress is saved but cannot be checked until this item "
                    "is in the catalog again."
                )
            elif state is None:
                warning = "This item gives no Mastery."
            elif row.is_active is False:
                warning = "This item is no longer in the active catalog."
            self._warning.setText(warning)
            self._warning.setVisible(bool(warning))

            has_rank = policy is None or state is not None
            for widget in (self._rank_label, self._rank, self._forma):
                widget.setEnabled(has_rank)
            self._rank.setRange(
                0, _UNRESOLVED_MAX_RANK if policy is None else policy.max_rank
            )
            self._rank.setSuffix("" if state is None else f" / {policy.max_rank}")
            self._rank.show_value(row.highest_credited_rank)
            self._meter.setVisible(state is not None)
            self._meter.set_progress(
                rank_fraction(row), done=state is ItemState.MASTERED
            )
            self._mastery.setVisible(state is not None)
            self._mastery.setText(
                f"{row.earned_mastery:,} of {row.max_mastery:,} Mastery"
            )
            self._master_button.setVisible(state is not None)
            self._master_button.setEnabled(state is not ItemState.MASTERED)
            self._master_button.setText(
                "Mastered" if state is ItemState.MASTERED else "Mark as mastered"
            )
            self._owned.setChecked(row.owned)
            self._crafted.setChecked(row.crafted)
            self._gilded.setChecked(row.gilded)
            self._gilded.setVisible(
                row.gilded
                or "gilded" in pending
                or (policy is not None and policy.credit_gate is CreditGate.GILDED)
            )
            self._ignored.setChecked(row.ignored)
            self._forma.show_value(row.forma_count)
            self._priority.show_value(row.priority or 0)
            stored_notes = (row.notes or "").strip() or None
            if "notes" not in pending and (
                is_new or self._entered_notes() != stored_notes
            ):
                self._notes.setPlainText(row.notes or "")
            self._shown = self._form_values() | {"notes": stored_notes}
            self._fill(pending)
            self._row = row
        finally:
            self._loading = False
        self._pages.setCurrentIndex(1)

    def flush(self) -> None:
        """Save a note or a number that is still being typed."""
        if self._row is None or self._loading or self._saving:
            return
        for field in (self._rank, self._forma, self._priority):
            field.interpretText()
        self._commit()

    def unsaved(self) -> str:
        """What could not be saved, in words, or "" when all is saved."""
        pending = self._pending()
        if not pending:
            return ""
        text = f"The last change to {self._row.name} is not saved."
        if not self._error.isHidden():
            text += f"\n\n{self._error.text()}"
        if pending.get("notes"):
            text += f"\n\nYour note:\n{pending['notes']}"
        return text

    def discard(self) -> None:
        """Forget what could not be saved; the next item loads afresh."""
        self._notes_timer.stop()
        self._row = None

    def eventFilter(self, watched, event) -> bool:
        if watched is self._notes and event.type() == QEvent.Type.FocusOut:
            self.flush()
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:
        self.flush()
        super().hideEvent(event)

    # --- Saving ----------------------------------------------------------

    def _entered_notes(self) -> str | None:
        return self._notes.toPlainText().strip() or None

    def _form_values(self) -> dict[str, object]:
        return {
            "highest_credited_rank": self._rank.value(),
            "owned": self._owned.isChecked(),
            "crafted": self._crafted.isChecked(),
            "gilded": self._gilded.isChecked(),
            "forma_count": self._forma.value(),
            "priority": self._priority.value() or None,
            "ignored": self._ignored.isChecked(),
            "notes": self._entered_notes(),
        }

    def _pending(self) -> dict[str, object]:
        """Fields of the form that differ from what is stored."""
        if self._row is None or self._saving:
            return {}
        return {
            name: value
            for name, value in self._form_values().items()
            if value != self._shown[name]
        }

    def _fill(self, values: dict[str, object]) -> None:
        """Put form values back into their fields; notes keep their text."""
        for name, field in (
            ("highest_credited_rank", self._rank),
            ("forma_count", self._forma),
            ("priority", self._priority),
        ):
            if name in values:
                field.setValue(values[name] or 0)
        for name, box in (
            ("owned", self._owned),
            ("crafted", self._crafted),
            ("gilded", self._gilded),
            ("ignored", self._ignored),
        ):
            if name in values:
                box.setChecked(values[name])

    def _notes_edited(self) -> None:
        if not self._loading and self._row is not None:
            self._notes_timer.start()

    def _request_mastered(self) -> None:
        self.flush()
        self.mark_mastered_requested.emit()

    def _commit(self) -> None:
        """Save the fields the user changed, and only those.

        A stored value the form cannot show exactly (a restored priority
        above the spin box range, for example) is therefore never
        overwritten by an edit to another field.

        A value the Mastery rules refuse goes back to the stored one with
        an explanation. Left in the form it would look saved, and it would
        hold back every later edit to the same item.
        """
        row = self._row
        if self._loading or self._saving or row is None:
            return
        self._notes_timer.stop()
        edits = self._pending()
        if not edits:
            return
        try:
            stored = database.get_progress(self._connection, row.item_id)
        except sqlite3.Error as exc:
            self._show_error(f"Not saved: {exc}")
            return
        stored = stored or UserItemProgress(item_id=row.item_id)
        # Ownership, notes, and the like stay editable on a restored row
        # that currently violates the Mastery rules.
        policy = None
        problem = ""
        if edits.keys() & _RULE_FIELDS:
            policy = database.overview_policy(row)
        if policy is not None:
            problem = _explain(policy, replace(stored, **edits))
        if problem:
            if _explain(policy, stored):
                problem += (
                    " The saved values break the same rules, so type the final "
                    "number instead of stepping to it."
                )
            self._loading = True
            try:
                self._fill({name: self._shown[name] for name in _RULE_FIELDS})
            finally:
                self._loading = False
            self._show_error(problem)
            policy = None
            edits = {
                name: value
                for name, value in edits.items()
                if name not in _RULE_FIELDS
            }
            if not edits:
                return
        wanted = replace(stored, **edits)
        only = next(iter(edits)) if len(edits) == 1 else None
        self._saving = True
        try:
            self._editor.apply(
                f"{row.name} edited",
                [row.item_id],
                lambda: database.upsert_progress(
                    self._connection,
                    wanted,
                    policy=policy,
                    catalog_item=database.hint_catalog_item(row),
                ),
                merge_key=f"{row.item_id}:{only}" if only in _STEPPED_FIELDS else None,
            )
        except (
            database.DatabaseError,
            database.ProgressValidationError,
            sqlite3.Error,
        ) as exc:
            self._show_error(f"Not saved: {exc}")
            return
        finally:
            self._saving = False
        if not problem:
            self._error.hide()

    def _show_error(self, text: str) -> None:
        self._error.setText(text)
        self._error.show()


def _rule_values(row: CatalogOverviewRow) -> tuple:
    return row.highest_credited_rank, row.forma_count, row.gilded


def _explain(policy, progress: UserItemProgress) -> str:
    """Say what a rejected edit needs, in the player's terms."""
    violations = progress_violations(
        policy,
        highest_credited_rank=progress.highest_credited_rank,
        gilded=progress.gilded,
        forma_count=progress.forma_count,
    )
    if not violations:
        return ""
    rank = progress.highest_credited_rank
    needed = {
        RULE_FORMA_UNLOCK_CAP: (
            f"Not saved: rank {rank} needs at least "
            f"{minimum_forma_count(policy, rank)} Forma."
        ),
        RULE_GILDING_GATE: (
            "Not saved: this item earns Mastery only after gilding. "
            "Tick Gilded first."
        ),
    }
    return " ".join(
        needed.get(violation.rule, f"Not saved: {violation.message}.")
        for violation in violations
    )
