"""Readable catalog groups and per-group progress.

The catalog stores a category and an optional subcategory; this module
maps them to the groups the interface shows and summarizes progress over
db.catalog_overview() rows. It has no Qt and no SQL.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from tenno_ledger.db import CatalogOverviewRow


@dataclass(frozen=True)
class CatalogGroup:
    key: str
    label: str
    category: str | None = None
    subcategory: str | None = None


GROUPS = (
    CatalogGroup("warframes", "Warframes", "warframe"),
    CatalogGroup("primary", "Primary", "weapon", "primary"),
    CatalogGroup("secondary", "Secondary", "weapon", "secondary"),
    CatalogGroup("melee", "Melee", "weapon", "melee"),
    # Ability weapons give no Mastery, so this group has no progress.
    CatalogGroup("exalted", "Exalted weapons", "weapon", "exalted"),
    CatalogGroup("companions", "Companions", "companion"),
    CatalogGroup("companion_weapons", "Companion weapons", "companion_weapon"),
    CatalogGroup("archwings", "Archwings", "archwing"),
    CatalogGroup("archwing_weapons", "Archwing weapons", "archwing_weapon"),
    CatalogGroup("modular", "Modular", "modular"),
    CatalogGroup("necramechs", "Necramechs", "necramech"),
    CatalogGroup("railjack", "Railjack", "railjack"),
)
# A category this module does not know stays visible here instead of
# disappearing from the interface.
OTHER = CatalogGroup("other", "Other")

_BY_CATEGORY = {(group.category, group.subcategory): group for group in GROUPS}


class ItemState(Enum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    MASTERED = "mastered"


def group_of(row: CatalogOverviewRow) -> CatalogGroup:
    """The group an overview row belongs to."""
    return (
        _BY_CATEGORY.get((row.category, row.subcategory))
        or _BY_CATEGORY.get((row.category, None))
        or OTHER
    )


def is_tracked(row: CatalogOverviewRow) -> bool:
    """Whether the row counts toward the active catalog's Mastery totals."""
    return bool(row.is_mastery_counted) and bool(row.is_active) and not row.ignored


def item_state(row: CatalogOverviewRow) -> ItemState | None:
    """Progress state, or None when the item has no Mastery state."""
    if row.mastered is None:
        return None
    if row.mastered:
        return ItemState.MASTERED
    if row.highest_credited_rank > 0:
        return ItemState.IN_PROGRESS
    return ItemState.NOT_STARTED


def ranks_left(row: CatalogOverviewRow) -> int | None:
    """Ranks still to earn, or None when the item has no maximum."""
    if row.mastered is None or row.max_rank is None:
        return None
    return max(0, row.max_rank - row.highest_credited_rank)


def rank_fraction(row: CatalogOverviewRow) -> float:
    """Share of the maximum rank already credited, from 0 to 1."""
    if row.mastered is None or not row.max_rank:
        return 0.0
    return min(1.0, row.highest_credited_rank / row.max_rank)


@dataclass(frozen=True)
class GroupProgress:
    group: CatalogGroup
    total: int
    mastered: int
    in_progress: int

    @property
    def not_started(self) -> int:
        return self.total - self.mastered - self.in_progress


def group_progress(
    rows: Iterable[CatalogOverviewRow], *, keep: str | None = None
) -> list[GroupProgress]:
    """Progress over tracked rows for every group present, in group order.

    The group with the key given as keep is listed even without rows.
    """
    counts: dict[CatalogGroup, list[int]] = {}
    for row in rows:
        if not is_tracked(row):
            continue
        count = counts.setdefault(group_of(row), [0, 0, 0])
        state = item_state(row)
        count[0] += 1
        count[1] += state is ItemState.MASTERED
        count[2] += state is ItemState.IN_PROGRESS
    return [
        GroupProgress(group, *counts.get(group, (0, 0, 0)))
        for group in (*GROUPS, OTHER)
        if group in counts or group.key == keep
    ]


def closest_to_mastered(
    rows: Iterable[CatalogOverviewRow], limit: int
) -> list[CatalogOverviewRow]:
    """Tracked items already started, fewest remaining ranks first."""
    started = [
        row
        for row in rows
        if is_tracked(row) and item_state(row) is ItemState.IN_PROGRESS
    ]
    started.sort(key=lambda row: (ranks_left(row), row.name.casefold()))
    return started[:limit]
