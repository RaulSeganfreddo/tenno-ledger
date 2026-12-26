"""Dashboard page: overall progress, progress per group, and what is close.

The total is deliberately labeled "Tracked equipment Mastery"; the page
never claims to know account Mastery or a distance to the next Mastery
Rank.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database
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
        self._maximum.setContentsMargins(0, 0, 0, 9)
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
        rows = database.catalog_overview(self._connection)
        groups = group_progress(rows)

        self._welcome.setVisible(not any(row.has_progress for row in rows))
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
        self._note.setText(_note_text(totals))


def _note_text(totals) -> str:
    """Transparency note describing what the displayed totals cover."""
    lines = [
        "Covers Mastery-counted equipment in the installed catalog. This is "
        "not account Mastery and not a distance to the next Mastery Rank."
    ]
    if totals.earned_inactive_mastery > 0:
        lines.append(
            f"The total includes {totals.earned_inactive_mastery:,} Mastery from "
            f"{totals.inactive_tracked_items:,} item(s) no longer in the "
            f"active catalog; the bar covers active items only."
        )
    if totals.ignored_items > 0:
        lines.append(
            f"{totals.ignored_items:,} ignored item(s) are excluded from "
            f"these totals."
        )
    if totals.unresolved_items > 0:
        lines.append(
            f"{totals.unresolved_items:,} item(s) with saved progress are not "
            f"in the catalog and are not counted."
        )
    return " ".join(lines)
