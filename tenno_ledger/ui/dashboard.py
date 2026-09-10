"""Dashboard page: catalog-wide Mastery totals.

The totals are deliberately labeled "Tracked equipment Mastery" and
"Remaining Mastery in this catalog"; the page never claims to know
account Mastery or a distance to the next Mastery Rank.
"""

from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from tenno_ledger import db as database


class DashboardPage(QWidget):
    """Headline numbers and catalog statistics."""

    def __init__(self, connection, parent=None):
        super().__init__(parent)
        self._connection = connection

        self._earned_value = _value_label()
        self._remaining_value = _value_label()
        self._progress = QProgressBar()
        self._progress.setTextVisible(True)
        self._progress.setFormat("%v / %m")

        mastery_group = QGroupBox("Tracked equipment Mastery")
        mastery_layout = QVBoxLayout(mastery_group)
        mastery_layout.addWidget(self._earned_value)
        mastery_layout.addWidget(self._progress)

        remaining_group = QGroupBox("Remaining Mastery in this catalog")
        remaining_layout = QVBoxLayout(remaining_group)
        remaining_layout.addWidget(self._remaining_value)

        self._stats = {
            key: QLabel()
            for key in (
                "catalog_items",
                "tracked_items",
                "mastered_items",
                "owned_items",
                "ignored_items",
                "unresolved_items",
            )
        }
        stats_group = QGroupBox("Catalog")
        stats_layout = QGridLayout(stats_group)
        rows = (
            ("catalog_items", "Items"),
            ("tracked_items", "Tracked (counted)"),
            ("mastered_items", "Mastered"),
            ("owned_items", "Owned"),
            ("ignored_items", "Ignored"),
            ("unresolved_items", "Unresolved progress"),
        )
        for row, (key, label) in enumerate(rows):
            stats_layout.addWidget(QLabel(label), row, 0)
            stats_layout.addWidget(self._stats[key], row, 1)

        self._note = QLabel()
        self._note.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(mastery_group)
        layout.addWidget(remaining_group)
        layout.addWidget(stats_group)
        layout.addWidget(self._note)
        layout.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        totals = database.mastery_totals(self._connection)
        self._earned_value.setText(f"{totals.earned_mastery:,}")
        self._remaining_value.setText(f"{totals.remaining_mastery:,}")
        # The bar tracks the active catalog only: earned Mastery from
        # tombstoned items is reported by the headline number and the
        # note, not by a ratio that could exceed the active maximum.
        earned_in_catalog = totals.earned_mastery - totals.earned_inactive_mastery
        maximum = max(1, totals.tracked_mastery)
        self._progress.setRange(0, maximum)
        self._progress.setValue(earned_in_catalog)
        labels = {
            "catalog_items": totals.catalog_items,
            "tracked_items": totals.tracked_items,
            "mastered_items": totals.mastered_items,
            "owned_items": totals.owned_items,
            "ignored_items": totals.ignored_items,
            "unresolved_items": totals.unresolved_items,
        }
        for key, value in labels.items():
            self._stats[key].setText(f"{value:,}")
        self._note.setText(_note_text(totals))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()


def _value_label() -> QLabel:
    label = QLabel()
    font = label.font()
    font.setPointSize(font.pointSize() + 10)
    font.setBold(True)
    label.setFont(font)
    return label


def _note_text(totals) -> str:
    """Transparency note describing what the displayed totals cover."""
    lines = [
        "Totals cover Mastery-counted equipment known to the installed "
        "catalog. They are not account Mastery and not a distance to the "
        "next Mastery Rank."
    ]
    if totals.earned_inactive_mastery > 0:
        lines.append(
            f"Tracked equipment Mastery includes "
            f"{totals.earned_inactive_mastery:,} Mastery from "
            f"{totals.inactive_tracked_items:,} item(s) no longer in the "
            f"active catalog; the bar covers active items only."
        )
    if totals.ignored_items > 0:
        lines.append(
            f"{totals.ignored_items:,} ignored item(s) are excluded from "
            f"these totals."
        )
    return " ".join(lines)
