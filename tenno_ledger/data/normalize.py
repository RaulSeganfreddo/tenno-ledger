import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from tenno_ledger.data.missions import build_mastery_sources, intrinsic_sources
from tenno_ledger.data.overrides import (
    EMPTY_OVERRIDES,
    Alias,
    ComponentFamily,
    Overrides,
    ReviewedItem,
    UnlinkedRecord,
)
from tenno_ledger.data.public_export import DeRecord, RegionRecord
from tenno_ledger.data.wiki import MissionRecord, WikiRecord
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    MasterySourceKind,
    RankUnlock,
    SourceReference,
)
from tenno_ledger.snapshot import (
    Snapshot,
    SnapshotViolation,
    SourceMetadata,
    build_snapshot,
    validate_snapshot,
)

class NormalizationError(Exception):
    """Base class for normalization failures."""


class UnclassifiableItem(NormalizationError):
    """The record cannot be mapped to a known category."""


class UnknownMasteryPolicy(NormalizationError):
    """The category has no reviewed Mastery policy."""


class MissingRankData(NormalizationError):
    """No source provides a maximum rank for this item."""


class ConflictingSourceValues(NormalizationError):
    """Sources disagree on a Mastery-bearing field."""


@dataclass(frozen=True)
class MatchResult:
    """Matched pairs and unmatched DE records."""

    items: tuple[tuple[DeRecord, WikiRecord], ...]
    unmatched: tuple[DeRecord, ...]


def match_records(
    de_records: Iterable[DeRecord],
    wiki_records: Iterable[WikiRecord],
) -> MatchResult:
    """Pair DE and Wiki records by internal name."""
    by_internal_name: dict[str, WikiRecord] = {}
    for wiki in wiki_records:
        if wiki.internal_name in by_internal_name:
            raise ConflictingSourceValues(
                f"duplicate wiki InternalName {wiki.internal_name!r}"
            )
        by_internal_name[wiki.internal_name] = wiki
    items = []
    unmatched = []
    for de in de_records:
        wiki = by_internal_name.get(de.unique_name)
        if wiki is None:
            unmatched.append(de)
        else:
            items.append((de, wiki))
    return MatchResult(tuple(items), tuple(unmatched))


def dedupe_wiki_records(
    wiki_records: Iterable[WikiRecord],
) -> tuple[list[WikiRecord], int]:
    """Drop wiki records sharing an internal name; return (kept, dropped).

    The wiki repeats some internal names for a second mode of the same
    weapon (the space and atmosphere entries of an Archgun, for example)
    and marks one of them with ``_IgnoreInMasteryCount``. The entry that
    is not ignored wins, so the mastery-bearing record survives; when
    both carry the same flag the first one is kept.
    """
    best: dict[str, WikiRecord] = {}
    order: list[str] = []
    dropped = 0
    for record in wiki_records:
        current = best.get(record.internal_name)
        if current is None:
            best[record.internal_name] = record
            order.append(record.internal_name)
            continue
        dropped += 1
        if current.ignore_in_mastery_count and not record.ignore_in_mastery_count:
            best[record.internal_name] = record
    return [best[name] for name in order], dropped


@dataclass(frozen=True)
class DeDedupeResult:
    """Outcome of collapsing DE records that share a unique name."""

    kept: tuple[DeRecord, ...]
    identical_duplicates: tuple[DeRecord, ...]
    conflicts: tuple[tuple[DeRecord, DeRecord], ...]


def dedupe_de_records(de_records: Iterable[DeRecord]) -> DeDedupeResult:
    """Collapse repeated DE unique names before matching.

    The same record can appear in more than one Public Export manifest.
    An exact repeat is dropped; two records that share a unique name but
    disagree on catalog-relevant fields are a source conflict and fail
    closed instead of silently keeping one of them.
    """
    kept: list[DeRecord] = []
    identical: list[DeRecord] = []
    conflicts: list[tuple[DeRecord, DeRecord]] = []
    by_name: dict[str, DeRecord] = {}
    for record in de_records:
        first = by_name.get(record.unique_name)
        if first is None:
            by_name[record.unique_name] = record
            kept.append(record)
        elif first == record:
            identical.append(record)
        else:
            conflicts.append((first, record))
    return DeDedupeResult(
        kept=tuple(kept),
        identical_duplicates=tuple(identical),
        conflicts=tuple(conflicts),
    )


@dataclass(frozen=True)
class NameOnlyCandidate:
    """A DE and Wiki record that agree only by display name.

    Diagnostics for human review: display names are data, not identity,
    so name equality never creates a match or an alias on its own.
    """

    de_unique_name: str
    de_name: str
    wiki_internal_name: str
    wiki_name: str


def find_name_only_candidates(
    de_records: Iterable[DeRecord],
    wiki_records: Iterable[WikiRecord],
) -> tuple[NameOnlyCandidate, ...]:
    """Report possible matches that only display names support."""
    by_name: dict[str, list[WikiRecord]] = {}
    for wiki in wiki_records:
        if wiki.name:
            by_name.setdefault(wiki.name.casefold(), []).append(wiki)
    candidates: list[NameOnlyCandidate] = []
    for de in de_records:
        for wiki in by_name.get(de.name.casefold(), ()):
            if wiki.internal_name == de.unique_name:
                continue
            candidates.append(
                NameOnlyCandidate(
                    de_unique_name=de.unique_name,
                    de_name=de.name,
                    wiki_internal_name=wiki.internal_name,
                    wiki_name=wiki.name or "",
                )
            )
    return tuple(
        sorted(candidates, key=lambda c: (c.de_unique_name, c.wiki_internal_name))
    )


def apply_aliases(
    de_records: Iterable[DeRecord],
    wiki_records: Iterable[WikiRecord],
    aliases: Iterable[Alias],
) -> list[WikiRecord]:
    """Correct wiki internal names using reviewed aliases.

    An alias maps a DE external id to the wiki page link of the same item.
    Only aliases whose DE record is present are applied; a missing wiki link
    for an active alias fails closed.
    """
    de_ids = {de.unique_name for de in de_records}
    corrected = list(wiki_records)
    by_link: dict[str, int] = {}
    for position, record in enumerate(corrected):
        if record.link is not None:
            by_link.setdefault(record.link, position)
    for alias in aliases:
        if alias.de_external_id not in de_ids:
            continue
        position = by_link.get(alias.wiki_link)
        if position is None:
            raise ConflictingSourceValues(
                f"alias wiki_link {alias.wiki_link!r} not found "
                f"for {alias.de_external_id}"
            )
        record = corrected[position]
        corrected[position] = replace(record, internal_name=alias.de_external_id)
    return corrected


# Reviewed Mastery policy defaults per category. Evidence: Warframe Wiki
# Mastery pages and game facts: weapons and companion weapons award 100
# points per rank, Warframes/Companions/Archwings/Necramechs 200. Modular
# equipment only credits Mastery after gilding. These values exist in no
# structured source and are reviewed constants, not parsed data.
POLICIES: dict[str, tuple[MasteryKind, int, CreditGate]] = {
    "weapon": (MasteryKind.PER_RANK, 100, CreditGate.NONE),
    "warframe": (MasteryKind.PER_RANK, 200, CreditGate.NONE),
    "companion": (MasteryKind.PER_RANK, 200, CreditGate.NONE),
    "companion_weapon": (MasteryKind.PER_RANK, 100, CreditGate.NONE),
    "archwing": (MasteryKind.PER_RANK, 200, CreditGate.NONE),
    "archwing_weapon": (MasteryKind.PER_RANK, 100, CreditGate.NONE),
    "necramech": (MasteryKind.PER_RANK, 200, CreditGate.NONE),
    "modular": (MasteryKind.PER_RANK, 100, CreditGate.GILDED),
}

# Reviewed: companions cap at rank 30; no structured source carries it.
COMPANION_MAX_RANK = 30

# Reviewed: rank-40 unlocks the +2 ranks per Forma only for these families.
RANK40_CATEGORIES = frozenset({"weapon", "archwing_weapon", "necramech"})

COMPANION_TYPES = frozenset(
    {"SENTINEL", "KAVAT", "KUBROW", "MOA", "HOUND", "PREDASITE", "VULPAPHYLA"}
)

MODULAR_PATH_MARKERS = {
    "/OperatorAmplifiers/": "amp",
    "/ModularMelee": "zaw",
    "/SUModular": "kitgun",
    "/InfKitGun": "kitgun",
    "/Hoverboard": "k_drive",
}

# Reviewed: these DE product categories are out of the v0.1 catalog scope
# because they do not award Mastery. Evidence: Warframe Wiki "Mastery Rank"
# page lists no Railjack armament among its Mastery sources (only Intrinsics).
EXCLUDED_PRODUCT_CATEGORIES: dict[str, str] = {
    "CrewShipWeapons": "Railjack armaments do not award Mastery",
}


def is_excluded(de: DeRecord) -> str | None:
    """Reviewed reason when the record is out of scope, else None."""
    return EXCLUDED_PRODUCT_CATEGORIES.get(de.product_category or "")


_ARCHWING_PREFIX = "<ARCHWING> "
_COLOR_MARKER = re.compile(r"<DT_[A-Z_]+>")


@dataclass(frozen=True)
class UncountedDisposition:
    """The record stays in the catalog but can never earn Mastery."""

    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class ExcludedDisposition:
    """The record is not catalog equipment at all."""

    reason: str
    evidence: str = ""


Disposition = UncountedDisposition | ExcludedDisposition | None


class ExcludedRecord(NormalizationError):
    """A reviewed disposition keeps this record out of the catalog."""

    def __init__(self, reason: str, evidence: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.evidence = evidence


def component_family(de: DeRecord, overrides: Overrides) -> ComponentFamily | None:
    """The reviewed modular family this DE record belongs to, if any."""
    for family in overrides.component_families:
        if family.de_path_marker in de.unique_name:
            return family
    return None


def unlinked_record(de: DeRecord, overrides: Overrides) -> UnlinkedRecord | None:
    """The reviewed entry for a DE record the Wiki does not identify."""
    for record in overrides.unlinked_de_records:
        if de.unique_name == record.de_external_id:
            return record
    return None


def can_build_without_wiki(de: DeRecord, overrides: Overrides) -> bool:
    """Whether a reviewed rule covers this DE record without a Wiki entry."""
    if unlinked_record(de, overrides) is not None:
        return True
    family = component_family(de, overrides)
    return family is not None and family.mastery_component_marker in de.unique_name


def disposition_for(
    de: DeRecord | None,
    wiki: WikiRecord | None,
    overrides: Overrides,
) -> Disposition:
    """Reviewed disposition for one record, or None when tracked.

    A DE record and its Wiki entry are both optional so that a
    Wiki-only entry can be classified too. Order matters: an explicit
    record decision wins over a path rule, a path rule wins over a
    family default, and wiki-side decisions apply only when the record
    is still undecided.
    """
    if de is not None:
        reason = is_excluded(de)
        if reason is not None:
            return ExcludedDisposition(reason)
        for record in overrides.uncounted_de_records:
            if de.unique_name == record.de_external_id:
                return UncountedDisposition(record.reason, record.evidence)
        for record in overrides.excluded_de_records:
            if de.unique_name == record.de_external_id:
                return ExcludedDisposition(record.reason, record.evidence)
        for path in overrides.excluded_de_paths:
            if path.marker in de.unique_name:
                return ExcludedDisposition(path.reason, path.evidence)
        family = component_family(de, overrides)
        if family is not None and family.mastery_component_marker not in de.unique_name:
            return ExcludedDisposition(family.component_reason, family.evidence)
    if wiki is not None:
        for entry in overrides.excluded_wiki_classes:
            if wiki.class_ == entry.wiki_class:
                return ExcludedDisposition(entry.reason, entry.evidence)
        for entry in overrides.excluded_wiki_entries:
            if wiki.internal_name == entry.wiki_internal_name:
                return ExcludedDisposition(entry.reason, entry.evidence)
        for entry in overrides.uncounted_wiki_classes:
            if wiki.class_ == entry.wiki_class:
                return UncountedDisposition(entry.reason, entry.evidence)
        if wiki.ignore_in_mastery_count is True:
            return UncountedDisposition(
                "The Wiki module marks this entry as ignored in the Mastery "
                f"count (_IgnoreInMasteryCount = true on {wiki.internal_name})."
            )
    return None


def normalize_item(
    de: DeRecord,
    wiki: WikiRecord | None,
    policies: Mapping[str, tuple[MasteryKind, int, CreditGate]] | None = None,
    mastery_requirement_overrides: Mapping[str, int] | None = None,
    overrides: Overrides | None = None,
) -> CatalogItem:
    """Combine a DE and Wiki record into a CatalogItem.

    Raises ExcludedRecord when a reviewed disposition keeps the record
    out of the catalog; callers that want to report exclusions instead
    should ask disposition_for() first.
    """
    reviews = overrides if overrides is not None else EMPTY_OVERRIDES
    policy_table = policies if policies is not None else POLICIES
    override_id = f"de:{de.unique_name}"
    mr_override = (
        mastery_requirement_overrides.get(override_id)
        if mastery_requirement_overrides is not None
        else None
    )
    disposition = disposition_for(de, wiki, reviews)
    if isinstance(disposition, ExcludedDisposition):
        raise ExcludedRecord(disposition.reason, disposition.evidence)
    uncounted = isinstance(disposition, UncountedDisposition)
    for override in reviews.counted_overrides:
        if de.unique_name == override.de_external_id:
            uncounted = False
    unlinked = unlinked_record(de, reviews)
    if unlinked is not None and wiki is not None:
        raise ConflictingSourceValues(
            f"{de.unique_name} now has a Wiki entry; remove it from "
            f"unlinked_de_records"
        )
    family = component_family(de, reviews)
    if family is not None:
        # A reviewed component family supplies the policy and the rank
        # cap; the wiki still supplies display data and provenance.
        category = family.category
        subcategory = family.subcategory
        kind = MasteryKind.PER_RANK
        points = family.points_per_rank
        gate = CreditGate(family.credit_gate)
        max_rank = family.max_rank
    else:
        category, subcategory = derive_category(de, wiki)
        try:
            kind, points, gate = policy_table[category]
        except KeyError:
            raise UnknownMasteryPolicy(category) from None
        if (
            category == "companion"
            and wiki is not None
            and wiki.type is not None
            and wiki.type.upper() in reviews.gilded_types()
        ):
            gate = CreditGate.GILDED
        if unlinked is not None:
            max_rank = _reviewed_max_rank(de, unlinked)
        else:
            max_rank = _resolve_max_rank(de, wiki, category)
    for override in reviews.credit_gate_overrides:
        if de.unique_name == override.de_external_id:
            gate = CreditGate(override.credit_gate)
    if uncounted:
        kind = MasteryKind.NONE
        points = 0
        gate = CreditGate.NONE
    rank_unlock = _resolve_rank_unlock(max_rank, category)
    mastery_requirement = _resolve_mastery_requirement(de, wiki, mr_override)
    policy = MasteryPolicy(
        kind=kind,
        max_rank=max_rank,
        points_per_rank=points,
        credit_gate=gate,
        rank_unlock=rank_unlock,
    )
    external_ids = [ExternalId("de", de.unique_name, de.name)] # list of external IDs for this item, starting with the DE record
    if wiki is not None:
        # The Wiki InternalName is the stable identity bridge: two items
        # (a Prime variant and its base, for example) can share a page
        # link, so the link is only a display reference.
        external_ids.append(ExternalId("wiki", wiki.internal_name, wiki.name))
    provenance = {"name": SourceReference("de", de.unique_name)} # map of what source provided which field.
    if family is not None:
        provenance["category"] = SourceReference("reviewed", f"family:{family.name}")
    elif wiki is not None:
        provenance["category"] = SourceReference("wiki", wiki.internal_name)
    else:
        provenance["category"] = SourceReference("de", de.unique_name)
    if mastery_requirement is not None:
        if mr_override is not None:
            provenance["mastery_requirement"] = SourceReference(
                "reviewed", f"override:{override_id}"
            )
        elif wiki is not None and wiki.mastery is not None:
            provenance["mastery_requirement"] = SourceReference(
                "wiki", wiki.internal_name
            )
        else:
            provenance["mastery_requirement"] = SourceReference("de", de.unique_name)
    if uncounted:
        provenance["mastery_policy"] = SourceReference(
            "reviewed", "disposition:uncounted"
        )
    elif family is not None:
        provenance["mastery_policy"] = SourceReference(
            "reviewed", f"family:{family.name}"
        )
    elif unlinked is not None:
        provenance["mastery_policy"] = SourceReference(
            "reviewed", f"record:{override_id}"
        )
    elif wiki is not None and wiki.max_rank is not None:
        provenance["mastery_policy"] = SourceReference("wiki", wiki.internal_name)
    elif de.max_level_cap is not None:
        provenance["mastery_policy"] = SourceReference("de", de.unique_name)
    else:
        provenance["mastery_policy"] = SourceReference("reviewed", f"category:{category}")
    wiki_page = ( # link to the wiki page for this item, if available
        f"https://wiki.warframe.com/w/{wiki.link}"
        if wiki is not None and wiki.link
        else None
    )
    if unlinked is not None:
        wiki_page = unlinked.wiki_page
    return CatalogItem(
        id=f"de:{de.unique_name}",
        name=_clean_display_name(de.name),
        description=_clean_description(de.description),
        category=category,
        subcategory=subcategory,
        mastery_requirement=mastery_requirement,
        mastery_policy=policy,
        is_mastery_counted=not uncounted,
        is_modular=family is not None or category == "modular",
        wiki_page=wiki_page,
        external_ids=tuple(external_ids),
        provenance=provenance,
    )


def reviewed_catalog_item(entry: ReviewedItem) -> CatalogItem:
    """A catalog item whose every field comes from a reviewed override."""
    reference = SourceReference("reviewed", f"item:de:{entry.de_external_id}")
    return CatalogItem(
        id=f"de:{entry.de_external_id}",
        name=entry.name,
        category=entry.category,
        mastery_policy=MasteryPolicy(
            kind=MasteryKind.PER_RANK,
            max_rank=entry.max_rank,
            points_per_rank=entry.points_per_rank,
            credit_gate=CreditGate(entry.credit_gate),
            rank_unlock=_resolve_rank_unlock(entry.max_rank, entry.category),
        ),
        is_mastery_counted=True,
        is_modular=False,
        wiki_page=entry.wiki_page,
        external_ids=(ExternalId("de", entry.de_external_id, entry.name),),
        provenance={
            "name": reference,
            "category": reference,
            "mastery_policy": reference,
        },
    )


def derive_category(de: DeRecord, wiki: WikiRecord | None) -> tuple[str, str | None]:
    """Derive category from Wiki, falling back to DE."""
    if wiki is not None:  # wiki wins, but if it doesn't have a category, fall back to DE
        category = _wiki_category(wiki)
        if category is not None:
            return category
    return _de_category(de)


def _wiki_category(wiki: WikiRecord) -> tuple[str, str | None] | None:
    """Category from Wiki fields, by priority."""
    match (wiki.class_, wiki.slot, wiki.type):
        case ("Exalted Weapon", _, _):
            return "weapon", "exalted"
        case (_, "Amp", _):
            return "modular", "amp"
        case (_, "Robotic", _):
            return "companion_weapon", None
        case (_, "Archgun" | "Archgun (Atmosphere)", _):
            return "archwing_weapon", "archgun"
        case (_, "Archmelee", _):
            return "archwing_weapon", "archmelee"
        case (_, "Primary" | "Secondary" | "Melee", _):
            return "weapon", wiki.slot.lower()
        case (_, _, "Warframe"):
            return "warframe", None
        case (_, _, "Archwing"):
            return "archwing", None
        case (_, _, "Necramech"):
            return "necramech", None
        case (_, _, t) if t is not None and t.upper() in COMPANION_TYPES:
            return "companion", None
    return None


_PRODUCT_CATEGORY: dict[str, tuple[str, str | None]] = {
    "Suits": ("warframe", None),
    "SpaceSuits": ("archwing", None),
    "MechSuits": ("necramech", None),
    "Sentinels": ("companion", None),
    "KubrowPets": ("companion", None),
    "SentinelWeapons": ("companion_weapon", None),
    "LongGuns": ("weapon", "primary"),
    "SpaceGuns": ("archwing_weapon", "archgun"),
    "SpaceMelee": ("archwing_weapon", "archmelee"),
}


def _de_category(de: DeRecord) -> tuple[str, str | None]:
    """Category from DE productCategory."""
    direct = _PRODUCT_CATEGORY.get(de.product_category)
    if direct is not None:
        return direct
    if de.product_category == "Melee":
        sub = _modular_subcategory(de.unique_name)
        return ("modular", sub) if sub else ("weapon", "melee")
    if de.product_category == "Pistols":
        sub = _modular_subcategory(de.unique_name)
        return ("modular", sub) if sub else ("weapon", "secondary")
    if de.product_category == "SpecialItems":
        return "weapon", "exalted"
    sub = _modular_subcategory(de.unique_name)
    if sub is not None:
        return "modular", sub
    raise UnclassifiableItem(f"{de.unique_name}: cannot derive category")


def _resolve_max_rank(de: DeRecord, wiki: WikiRecord | None, category: str) -> int:
    if wiki is not None and wiki.max_rank is not None:
        if de.max_level_cap is not None and de.max_level_cap != wiki.max_rank:
            raise ConflictingSourceValues(
                f"{de.unique_name}: DE maxLevelCap {de.max_level_cap} "
                f"vs wiki MaxRank {wiki.max_rank}"
            )
        return wiki.max_rank
    if de.max_level_cap is not None:
        return de.max_level_cap
    if category == "companion":
        return COMPANION_MAX_RANK
    raise MissingRankData(de.unique_name)


def _reviewed_max_rank(de: DeRecord, record: UnlinkedRecord) -> int:
    if de.max_level_cap is not None and de.max_level_cap != record.max_rank:
        raise ConflictingSourceValues(
            f"{de.unique_name}: DE maxLevelCap {de.max_level_cap} "
            f"vs reviewed max_rank {record.max_rank}"
        )
    return record.max_rank


def _resolve_mastery_requirement(
    de: DeRecord,
    wiki: WikiRecord | None,
    override_value: int | None = None,
) -> int | None:
    if override_value is not None:
        return override_value
    if wiki is not None and wiki.mastery is not None:
        if de.mastery_req is not None and de.mastery_req != wiki.mastery:
            raise ConflictingSourceValues(
                f"{de.unique_name}: DE masteryReq {de.mastery_req} "
                f"vs wiki Mastery {wiki.mastery}"
            )
        return wiki.mastery
    return de.mastery_req


def _resolve_rank_unlock(max_rank: int, category: str) -> RankUnlock:
    if max_rank == 40 and category in RANK40_CATEGORIES:
        return RankUnlock.FORMA_PLUS_TWO
    return RankUnlock.FIXED


def _modular_subcategory(path: str) -> str | None:
    """Detect modular subtype from the unique name path."""
    for marker, sub in MODULAR_PATH_MARKERS.items():
        if marker in path:
            return sub
    return None


def _clean_display_name(name: str) -> str:
    """Strip the <ARCHWING> display-name prefix."""
    if name.startswith(_ARCHWING_PREFIX):
        return name[len(_ARCHWING_PREFIX):]
    return name


def _clean_description(text: str | None) -> str | None:
    """Drop the damage-type color markers the game puts before a word."""
    return None if text is None else _COLOR_MARKER.sub("", text)


class DuplicateDeRecordsError(NormalizationError):
    """Two DE records share a unique name but disagree on catalog fields."""

    def __init__(self, conflicts: Iterable[tuple[DeRecord, DeRecord]]) -> None:
        self.conflicts = tuple(conflicts)
        super().__init__(f"{len(self.conflicts)} duplicate DE record conflicts")


class RecordNormalizationError(NormalizationError):
    """One DE record could not be normalized into a catalog item."""

    def __init__(self, de_unique_name: str, reason: str) -> None:
        self.de_unique_name = de_unique_name
        self.reason = reason
        super().__init__(f"{de_unique_name}: {reason}")


class UnclassifiedRecordsError(NormalizationError):
    """Source records without a reviewed disposition block the build."""

    def __init__(self, entries: Iterable[str]) -> None:
        self.entries = tuple(entries)
        super().__init__(
            f"{len(self.entries)} records have no reviewed disposition"
        )


class MasterySourceError(NormalizationError):
    """The Star Chart sources and the reviewed entries do not agree."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = tuple(problems)
        super().__init__(
            f"{len(self.problems)} mastery source problems: "
            + "; ".join(self.problems)
        )


class SnapshotValidationError(NormalizationError):
    """The assembled snapshot breaks a validation rule."""

    def __init__(self, violations: Iterable[SnapshotViolation]) -> None:
        self.violations = tuple(violations)
        super().__init__(
            f"snapshot validation failed with {len(self.violations)} violations"
        )


@dataclass(frozen=True)
class CatalogCandidate:
    """A validated catalog snapshot with the counters describing its build."""

    snapshot: Snapshot
    item_count: int
    uncounted_count: int
    matched_count: int
    excluded_count: int
    reviewed_item_count: int
    wiki_duplicates_dropped: int
    identical_de_duplicates_dropped: int
    node_count: int
    junction_count: int
    intrinsic_count: int


def build_catalog_candidate(
    de_records: Iterable[DeRecord],
    wiki_records: Iterable[WikiRecord],
    overrides: Overrides,
    sources: Iterable[SourceMetadata],
    *,
    generated_at: str | None = None,
    star_chart: tuple[Iterable[RegionRecord], Iterable[MissionRecord]] | None = None,
) -> CatalogCandidate:
    """Build and validate one complete catalog candidate.

    This is the single pipeline that builds a catalog: it collapses
    repeated source records, applies reviewed aliases and dispositions,
    normalizes every in-scope record, and validates the complete
    snapshot before returning it.

    The function performs no I/O: callers load the sources and the
    overrides, then persist the returned snapshot. The build is
    fail-closed, and each failure raises its own error: duplicate DE
    identities, a normalization failure on one record, records without
    a reviewed disposition, and validation violations. A normalization
    failure is reported before the unclassified check runs.

    ``star_chart`` is (regions, missions). Without it, as in the fixtures
    build, the only mastery sources are the reviewed Intrinsics and the
    Star Chart maximum is not checked.
    """
    dedupe = dedupe_de_records(de_records)
    if dedupe.conflicts:
        raise DuplicateDeRecordsError(dedupe.conflicts)
    de_records = dedupe.kept
    wiki_records = apply_aliases(de_records, wiki_records, overrides.aliases)
    wiki_records, wiki_duplicates = dedupe_wiki_records(wiki_records)
    mr_overrides = {
        override.item_id: override.mastery_requirement
        for override in overrides.mastery_requirement_overrides
    }
    out_of_scope = [record for record in de_records if is_excluded(record) is not None]
    in_scope = [record for record in de_records if is_excluded(record) is None]
    # match_records() raises NormalizationError when the sources cannot be
    # paired at all; that failure is distinct from a per-record one.
    match = match_records(in_scope, wiki_records)

    items: list[CatalogItem] = []
    excluded_count = len(out_of_scope)
    uncounted_count = 0
    unclassified: list[str] = []

    def build(de: DeRecord, wiki: WikiRecord | None) -> bool:
        nonlocal uncounted_count
        try:
            item = normalize_item(
                de,
                wiki,
                mastery_requirement_overrides=mr_overrides,
                overrides=overrides,
            )
        except ExcludedRecord:
            return False
        except NormalizationError as exc:
            raise RecordNormalizationError(de.unique_name, str(exc)) from exc
        items.append(item)
        if not item.is_mastery_counted:
            uncounted_count += 1
        return True

    for de in match.unmatched:
        disposition = disposition_for(de, None, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded_count += 1
            continue
        if not can_build_without_wiki(de, overrides):
            unclassified.append(f"{de.name} ({de.unique_name})")
            continue
        build(de, None)

    for de, wiki in match.items:
        disposition = disposition_for(de, wiki, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded_count += 1
            continue
        if not build(de, wiki):
            excluded_count += 1

    # Wiki entries that neither match a DE record nor carry a reviewed
    # disposition would silently vanish from the catalog.
    de_names = {record.unique_name for record in de_records}
    for wiki in wiki_records:
        if wiki.internal_name in de_names:
            continue
        if disposition_for(None, wiki, overrides) is None:
            unclassified.append(
                f"wiki-only {wiki.name!r} ({wiki.internal_name})"
            )

    if unclassified:
        raise UnclassifiedRecordsError(unclassified)

    source_names = de_names | {record.internal_name for record in wiki_records}
    for entry in overrides.reviewed_items:
        if entry.de_external_id in source_names:
            raise ConflictingSourceValues(
                f"reviewed item {entry.de_external_id} now exists in a "
                f"source; remove it from reviewed_items"
            )
        items.append(reviewed_catalog_item(entry))

    if star_chart is None:
        mastery_sources = intrinsic_sources(overrides)
    else:
        built = build_mastery_sources(*star_chart, overrides)
        if built.problems:
            raise MasterySourceError(built.problems)
        mastery_sources = built.sources
    kinds = Counter(source.kind for source in mastery_sources)

    snapshot = build_snapshot(
        items,
        sources,
        generated_at=generated_at,
        mastery_sources=mastery_sources,
    )
    violations = validate_snapshot(snapshot)
    if violations:
        raise SnapshotValidationError(violations)
    return CatalogCandidate(
        snapshot=snapshot,
        item_count=len(items),
        uncounted_count=uncounted_count,
        matched_count=len(match.items),
        excluded_count=excluded_count,
        reviewed_item_count=len(overrides.reviewed_items),
        wiki_duplicates_dropped=wiki_duplicates,
        identical_de_duplicates_dropped=len(dedupe.identical_duplicates),
        node_count=kinds[MasterySourceKind.NODE],
        junction_count=kinds[MasterySourceKind.JUNCTION],
        intrinsic_count=kinds[MasterySourceKind.INTRINSIC],
    )
