"""Dashboard page: overall progress, progress per group, and what is close.

Account Mastery and the distance to the next Mastery Rank appear only once
a profile import has filled in the non-item sources. Until then the page
knows "Tracked equipment Mastery" alone and says that it is not more.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
from tenno_ledger.account import AccountMastery, account_mastery
from tenno_ledger.groups import closest_to_mastered, group_progress
from tenno_ledger.ui import theme
from tenno_ledger.ui.images import ItemImages
from tenno_ledger.ui.widgets import Card, GroupRow, ItemRow, Meter, text_label

CLOSEST_SHOWN = 7
_HEADING = QFont.Weight.DemiBold


class DashboardPage(QWidget):
    """Headline numbers, group progress, and the items nearest to done."""

    group_activated = Signal(str)
    item_activated = Signal(str)
    import_requested = Signal()

    def __init__(self, connection, images: ItemImages | None = None, parent=None):
        super().__init__(parent)
        self._connection = connection
        self._images = images if images is not None else ItemImages()

        self._welcome = self._build_welcome()
        self._note = text_label(delta=-0.5, muted=True, wrap=True)
        lists = QHBoxLayout()
        lists.setSpacing(16)
        lists.addWidget(self._build_groups(), 5)
        lists.addWidget(self._build_closest(), 4)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(16)
        layout.addWidget(self._welcome)
        self._account_card = self._build_account()
        layout.addWidget(self._account_card)
        layout.addWidget(self._build_total())
        layout.addLayout(lists)
        layout.addWidget(self._note)
        layout.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)
        # The scroll area would otherwise paint the card color behind it.
        content.setAutoFillBackground(False)
        area.viewport().setAutoFillBackground(False)
        self.refresh()

    def _build_welcome(self) -> QWidget:
        card = Card()
        layout = QHBoxLayout(card)
        layout.setContentsMargins(24, 18, 24, 18)
        words = QVBoxLayout()
        words.addWidget(text_label("Start from your profile", delta=2, weight=_HEADING))
        words.addWidget(
            text_label(
                "Import a saved copy of your Warframe profile to fill in "
                "every rank at once.",
                muted=True,
                wrap=True,
            )
        )
        layout.addLayout(words, 1)
        button = QPushButton("Import Warframe profile…")
        button.setProperty(theme.PRIMARY, True)
        button.clicked.connect(self.import_requested)
        layout.addWidget(button)
        return card

    def _build_account(self) -> QWidget:
        # Every text is set by _show_account(): without an import not even a
        # hidden label may name an account total.
        self._account_title = text_label(muted=True)
        self._account_total = text_label(delta=26, weight=_HEADING)
        self._account_rank = text_label(delta=9, weight=_HEADING)
        self._account_rank_label = text_label(muted=True)
        self._account_meter = Meter(12)
        self._account_next = text_label(muted=True)
        self._account_date = text_label(muted=True)
        self._part_labels: list[tuple[QLabel, QLabel, QLabel]] = []

        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(self._account_title)
        left.addWidget(self._account_total)
        right = QVBoxLayout()
        right.setSpacing(0)
        right.addStretch(1)
        right.addWidget(self._account_rank)
        right.addWidget(self._account_rank_label)
        right.addSpacing(8)
        top = QHBoxLayout()
        top.addLayout(left, 1)
        top.addLayout(right)
        below = QHBoxLayout()
        below.addWidget(self._account_date)
        below.addStretch(1)
        below.addWidget(self._account_next)
        self._parts_layout = QHBoxLayout()
        self._parts_layout.setSpacing(20)

        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self._account_meter)
        layout.addLayout(below)
        layout.addSpacing(6)
        layout.addLayout(self._parts_layout)
        return card

    def _show_account(self, account: AccountMastery | None) -> None:
        self._account_card.setVisible(account is not None)
        # One headline number: equipment steps back once the total is known.
        self._earned.setFont(
            theme.scaled_font(26 if account is None else 12, _HEADING)
        )
        self._maximum.setContentsMargins(0, 0, 0, 9 if account is None else 3)
        if account is None:
            for label in (
                self._account_title,
                self._account_total,
                self._account_rank,
                self._account_rank_label,
                self._account_next,
                self._account_date,
            ):
                label.clear()
            self._account_meter.setAccessibleName("")
            return
        partial = account.uncounted > 0
        at_least = "At least " if partial else ""
        self._account_title.setText("Account Mastery")
        self._account_total.setText(f"{at_least}{account.total:,}")
        self._account_rank.setText(f"{at_least}{account.rank}")
        self._account_rank_label.setText("Mastery Rank reached by points")
        self._account_meter.setAccessibleName(
            f"Progress to Mastery Rank {account.rank + 1}"
        )
        self._account_meter.set_progress(account.rank_fraction)
        self._account_next.setText(
            f"{'At most ' if partial else ''}{account.to_next_rank:,} to Mastery "
            f"Rank {account.rank + 1}"
        )
        # The date part of a timestamp that was checked when it was stored.
        self._account_date.setText(f"Profile imported on {account.imported_at[:10]}")
        while len(self._part_labels) < len(account.parts):
            labels = (
                text_label(muted=True),
                text_label(delta=4, weight=_HEADING),
                text_label(muted=True),
            )
            column = QVBoxLayout()
            column.setSpacing(0)
            for label in labels:
                column.addWidget(label)
            self._parts_layout.addLayout(column, 1)
            self._part_labels.append(labels)
        for index, labels in enumerate(self._part_labels):
            shown = index < len(account.parts)
            for label in labels:
                label.setVisible(shown)
            if shown:
                part = account.parts[index]
                labels[0].setText(part.label)
                labels[1].setText(f"{part.earned:,}")
                labels[2].setText(f"of {part.maximum:,}")

    def _build_total(self) -> QWidget:
        self._earned = text_label(delta=26, weight=_HEADING)
        self._maximum = text_label(delta=4, muted=True)
        self._percent = text_label(muted=True)
        self._remaining = text_label(muted=True)
        self._meter = Meter(12)
        self._meter.setAccessibleName("Tracked equipment Mastery")
        self._counts = {
            key: text_label(delta=9, weight=_HEADING)
            for key in ("mastered", "in_progress", "not_started")
        }

        number = QHBoxLayout()
        number.setSpacing(12)
        number.addWidget(self._earned)
        number.addWidget(self._maximum, 0, Qt.AlignmentFlag.AlignBottom)
        number.addStretch(1)
        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(text_label("Tracked equipment Mastery", muted=True))
        left.addLayout(number)
        top = QHBoxLayout()
        top.setSpacing(28)
        top.addLayout(left, 1)
        for key, name in (
            ("mastered", "Mastered"),
            ("in_progress", "In progress"),
            ("not_started", "Not started"),
        ):
            column = QVBoxLayout()
            column.setSpacing(0)
            column.addStretch(1)
            column.addWidget(self._counts[key])
            column.addWidget(text_label(name, muted=True))
            column.addSpacing(8)
            top.addLayout(column)
        below = QHBoxLayout()
        below.addWidget(self._percent)
        below.addStretch(1)
        below.addWidget(self._remaining)

        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addLayout(top)
        layout.addWidget(self._meter)
        layout.addLayout(below)
        return card

    def _build_groups(self) -> QWidget:
        card = Card()
        self._groups_layout = QVBoxLayout(card)
        self._groups_layout.setContentsMargins(12, 16, 12, 14)
        self._groups_layout.setSpacing(1)
        heading = text_label("Progress by category", delta=1.5, weight=_HEADING)
        heading.setContentsMargins(8, 0, 0, 6)
        self._groups_layout.addWidget(heading)
        self._groups_layout.addStretch(1)
        self._group_rows: list[GroupRow] = []
        return card

    def _build_closest(self) -> QWidget:
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 16, 12, 14)
        layout.setSpacing(1)
        heading = text_label("Closest to mastered", delta=1.5, weight=_HEADING)
        heading.setContentsMargins(8, 0, 0, 6)
        layout.addWidget(heading)
        self._closest_rows = [ItemRow(self._images) for _ in range(CLOSEST_SHOWN)]
        for button in self._closest_rows:
            button.clicked.connect(
                lambda _checked=False, button=button: self.item_activated.emit(
                    button.row.item_id
                )
            )
            layout.addWidget(button)
        self._closest_empty = text_label(
            "Items you have started ranking appear here.", muted=True, wrap=True
        )
        self._closest_empty.setContentsMargins(8, 0, 8, 0)
        layout.addWidget(self._closest_empty)
        layout.addStretch(1)
        return card

    def refresh(self) -> None:
        totals = database.mastery_totals(self._connection)
        account = account_mastery(self._connection)
        rows = database.catalog_overview(self._connection)
        groups = group_progress(rows)

        self._welcome.setVisible(not any(row.has_progress for row in rows))
        self._show_account(account)
        self._earned.setText(f"{totals.earned_mastery:,}")
        self._maximum.setText(f"of {totals.tracked_mastery:,}")
        self._remaining.setText(
            f"{totals.remaining_mastery:,} remaining in this catalog"
        )
        # The bar tracks the active catalog only: earned Mastery from
        # tombstoned items is reported by the headline number and the
        # note, not by a ratio that could exceed the active maximum.
        earned_in_catalog = totals.earned_mastery - totals.earned_inactive_mastery
        fraction = earned_in_catalog / max(1, totals.tracked_mastery)
        self._percent.setText(f"{fraction:.1%} complete")
        self._meter.set_progress(fraction, done=fraction >= 1.0)
        for key in self._counts:
            count = sum(getattr(progress, key) for progress in groups)
            self._counts[key].setText(f"{count:,}")

        while len(self._group_rows) < len(groups):
            button = GroupRow()
            button.clicked.connect(
                lambda _checked=False, button=button: self.group_activated.emit(
                    button.progress.group.key
                )
            )
            # Before the stretch that closes the column.
            self._groups_layout.insertWidget(self._groups_layout.count() - 1, button)
            self._group_rows.append(button)
        for button, progress in zip(self._group_rows, groups):
            button.set_progress(progress)
        for index, button in enumerate(self._group_rows):
            button.setVisible(index < len(groups))

        closest = closest_to_mastered(rows, CLOSEST_SHOWN)
        for button, row in zip(self._closest_rows, closest):
            button.set_row(row)
        for index, button in enumerate(self._closest_rows):
            button.setVisible(index < len(closest))
        self._closest_empty.setVisible(not closest)
        self._note.setText(
            _note_text(
                totals, account, database.has_mastery_sources(self._connection)
            )
        )


def _note_text(
    totals, account: AccountMastery | None, has_sources: bool
) -> str:
    """Transparency note describing what the displayed totals cover."""
    if account is None:
        lines = [
            "Covers Mastery-counted equipment in the installed catalog. This is "
            "not account Mastery and not a distance to the next Mastery Rank.",
            "Import your profile to see them."
            if has_sources
            else "To see them, build the catalog again with the setup tools, as "
            "the README explains, and then import your profile.",
        ]
    else:
        lines = [
            "Account Mastery follows your last import and the ranks you edit "
            "here. The game raises your rank only after its test."
        ]
        if account.uncounted > 0:
            lines.append(
                f"{account.uncounted:,} imported or restored entries could not "
                f"be counted, so the real total may be higher."
            )
        if account.gilded_items > 0:
            lines.append(
                f"It assumes that {account.gilded_items:,} item(s) that need "
                f"gilding are gilded; if one is not, correct its rank in the "
                f"catalog."
            )
        if account.marked_sources > 0:
            lines.append(
                f"It includes {account.marked_mastery:,} Mastery that rests only "
                f"on your marks, on {account.marked_sources:,} mission(s), "
                f"Junction(s), or Intrinsic(s)."
            )
        if account.inactive_mastery > 0:
            lines.append(
                f"It includes {account.inactive_mastery:,} Mastery from missions "
                f"or Intrinsics no longer in the catalog."
            )
    if totals.earned_inactive_mastery > 0:
        lines.append(
            f"Tracked equipment Mastery includes {totals.earned_inactive_mastery:,} "
            f"Mastery from {totals.inactive_tracked_items:,} item(s) no longer in the "
            f"active catalog; the bar covers active items only."
        )
    if totals.ignored_items > 0:
        lines.append(
            f"{totals.ignored_items:,} ignored item(s) are excluded from "
            f"Tracked equipment Mastery."
        )
    if totals.unresolved_items > 0:
        lines.append(
            f"{totals.unresolved_items:,} item(s) with saved progress are not "
            f"in the catalog and are not counted."
        )
    return " ".join(lines)
