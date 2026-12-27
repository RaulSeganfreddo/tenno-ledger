"""Account Mastery and the groups of its non-item sources.

This module has no Qt and no SQL. The game counts equipment, Star Chart
nodes and Junctions (twice, with the Steel Path), and Intrinsics; only a
profile import fills in the last three, so there is no account total
without one.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from tenno_ledger import db
from tenno_ledger.db import SourceOverviewRow
from tenno_ledger.mastery import rank_for_points, rank_threshold
from tenno_ledger.models import MasterySourceKind


@dataclass(frozen=True)
class MasteryPart:
    """One line of the breakdown, named as the game names it."""

    label: str
    earned: int
    maximum: int  # of the active catalog


@dataclass(frozen=True)
class AccountMastery:
    """What the game credited as of the last import, plus the player's marks."""

    parts: tuple[MasteryPart, ...]
    imported_at: str
    uncounted: int  # entries that may hold Mastery the total lacks
    inactive_mastery: int  # from sources no longer in the catalog
    gilded_items: int  # counted on the assumption that they are gilded
    marked_mastery: int  # included in the total, resting on marks alone
    marked_sources: int  # the sources that Mastery comes from

    @property
    def total(self) -> int:
        return sum(part.earned for part in self.parts)

    @property
    def rank(self) -> int:
        """The rank these points reach; the game also asks for its test."""
        return rank_for_points(self.total)

    @property
    def to_next_rank(self) -> int:
        return rank_threshold(self.rank + 1) - self.total

    @property
    def rank_fraction(self) -> float:
        """Progress from the reached rank to the next one, from 0 to 1."""
        start = rank_threshold(self.rank)
        return (self.total - start) / (rank_threshold(self.rank + 1) - start)


def account_mastery(connection) -> AccountMastery | None:
    """The account total, or None before an import filled in the sources.

    A catalog without sources cannot describe that progress, so it gives no
    total either.
    """
    state = db.get_profile_import_state(connection)
    if state is None or not db.has_mastery_sources(connection):
        return None
    sources = db.source_overview(connection)
    chart = [row for row in sources if not is_intrinsic(row)]
    chart_maximum = _active_maximum(chart) // 2  # each mode awards half
    steel_path = sum(row.steel_path_mastery for row in chart)
    parts = [
        MasteryPart(
            "Equipment",
            db.credited_equipment_mastery(connection),
            db.equipment_maximum(connection),
        ),
        MasteryPart(
            "Star Chart",
            sum(row.earned_mastery for row in chart) - steel_path,
            chart_maximum,
        ),
        MasteryPart("Steel Path", steel_path, chart_maximum),
    ]
    parts += [
        MasteryPart(
            group.label,
            sum(row.earned_mastery for row in group.rows),
            _active_maximum(group.rows),
        )
        for group in source_groups(sources)
        if group.is_intrinsic
    ]
    marked = [row.marked_mastery for row in sources if row.marked_mastery]
    return AccountMastery(
        parts=tuple(parts),
        imported_at=state.imported_at,
        uncounted=(
            state.unmatched_items
            + state.unmatched_sources
            + state.unreadable
            + db.unresolved_progress_count(connection)
        ),
        inactive_mastery=sum(
            row.earned_mastery for row in sources if not row.is_active
        ),
        gilded_items=db.gilded_item_count(connection),
        marked_mastery=sum(marked),
        marked_sources=len(marked),
    )


def _active_maximum(rows: Iterable[SourceOverviewRow]) -> int:
    return sum(row.maximum_mastery for row in rows if row.is_active)


def is_intrinsic(row: SourceOverviewRow) -> bool:
    return row.kind is MasterySourceKind.INTRINSIC


@dataclass(frozen=True)
class SourceGroup:
    """A star system, or one family of Intrinsics."""

    label: str
    is_intrinsic: bool
    rows: tuple[SourceOverviewRow, ...]

    @property
    def active_rows(self) -> tuple[SourceOverviewRow, ...]:
        """The rows that can still be worked on, which the counts cover."""
        return tuple(row for row in self.rows if row.is_active)

    @property
    def remaining_mastery(self) -> int:
        return sum(row.remaining_mastery for row in self.rows)


def source_groups(rows: Iterable[SourceOverviewRow]) -> list[SourceGroup]:
    """Star systems by name, then the Intrinsics.

    Sources that award nothing are left out, and so are inactive ones
    without credited Mastery: there is nothing to do about either.
    """
    groups: dict[tuple[bool, str], list[SourceOverviewRow]] = {}
    for row in rows:
        if row.maximum_mastery and (row.is_active or row.earned_mastery):
            groups.setdefault((is_intrinsic(row), row.group), []).append(row)
    return [
        SourceGroup(
            label=f"{name} Intrinsics" if intrinsic else name,
            is_intrinsic=intrinsic,
            rows=tuple(
                sorted(
                    members, key=lambda row: (row.name.casefold(), row.source_id)
                )
            ),
        )
        for (intrinsic, name), members in sorted(
            groups.items(), key=lambda entry: (entry[0][0], entry[0][1].casefold())
        )
    ]
