from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class MasteryKind(StrEnum):
    """Whether an item awards Mastery."""

    PER_RANK = "per_rank"
    NONE = "none"


class CreditGate(StrEnum):
    """Whether gilding gates Mastery credit."""

    NONE = "none"
    GILDED = "gilded"


class RankUnlock(StrEnum):
    """How ranks above 30 unlock."""

    FIXED = "fixed"  # max rank 30
    FORMA_PLUS_TWO = "forma_plus_two"  # max rank > 30 (rank-40, e.g. Kuva)


@dataclass(frozen=True)
class SourceReference:
    """A source key and its external id."""

    source: str  # What source
    external_id: str  # The ID of the item in that source


@dataclass(frozen=True)
class ExternalId:
    """A source-qualified external identifier."""

    source: str  # What source
    external_id: str  # The ID of the item in that source
    external_name: str | None = None  # name that can be used to identify the item, e.g. in error messages


@dataclass(frozen=True)
class MasteryPolicy:
    """How Mastery is calculated for a category."""

    kind: MasteryKind
    max_rank: int
    points_per_rank: int
    credit_gate: CreditGate
    rank_unlock: RankUnlock

    def __post_init__(self) -> None:  # Validate the mastery policy
        if self.max_rank < 0:
            raise ValueError(f"max_rank must be non-negative, got {self.max_rank}")
        if self.points_per_rank < 0:
            raise ValueError(
                f"points_per_rank must be non-negative, got {self.points_per_rank}"
            )
        if self.kind is MasteryKind.PER_RANK and (
            self.max_rank == 0 or self.points_per_rank == 0
        ):
            raise ValueError(
                "per_rank policy requires positive max_rank and points_per_rank, "
                f"got max_rank={self.max_rank}, points_per_rank={self.points_per_rank}"
            )


class MasterySourceKind(StrEnum):
    """Which non-item source awards Mastery."""

    NODE = "node"
    JUNCTION = "junction"
    INTRINSIC = "intrinsic"


@dataclass(frozen=True)
class MasterySource:
    """A non-item source of Mastery: a node, a Junction, or an Intrinsic.

    A source that awards nothing is kept with zero points, so a known
    mission without Mastery is never confused with an unknown one.
    """

    id: str
    kind: MasterySourceKind
    name: str
    group: str  # star system, "Railjack", or "Drifter"
    max_level: int
    points_per_level: int
    external_ids: tuple[ExternalId, ...]
    provenance: Mapping[str, SourceReference]

    def __post_init__(self) -> None:
        if self.max_level < 1:
            raise ValueError(f"max_level must be at least 1, got {self.max_level}")
        if self.kind is not MasterySourceKind.INTRINSIC and self.max_level != 1:
            raise ValueError(f"a {self.kind} has max_level 1, got {self.max_level}")
        if self.points_per_level < 0:
            raise ValueError(
                f"points_per_level must be non-negative, got {self.points_per_level}"
            )


@dataclass(frozen=True)
class CatalogItem:
    """A normalized catalog item."""

    id: str
    name: str
    category: str
    mastery_policy: MasteryPolicy
    is_mastery_counted: bool
    is_modular: bool
    external_ids: tuple[ExternalId, ...]
    provenance: Mapping[str, SourceReference]
    name_en: str | None = None
    description: str | None = None
    subcategory: str | None = None
    variant: str | None = None
    mastery_requirement: int | None = None
    wiki_page: str | None = None
    icon_id: str | None = None


@dataclass(frozen=True)
class UserItemProgress:
    """Personal progress for one canonical item.

    highest_credited_rank is the greatest rank that awarded Mastery, not
    the item's current rank after Forma. owned is present-tense inventory
    state; no implication is enforced between owned, crafted, gilded, and
    highest_credited_rank.
    """

    item_id: str
    highest_credited_rank: int = 0
    owned: bool = False
    crafted: bool = False
    gilded: bool = False
    forma_count: int = 0
    priority: int | None = None
    ignored: bool = False
    notes: str | None = None
    updated_at: str | None = None  # UTC RFC 3339; set when the row is written
