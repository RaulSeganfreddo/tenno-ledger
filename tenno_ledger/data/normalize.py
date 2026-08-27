from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from tenno_ledger.data.overrides import Alias
from tenno_ledger.data.public_export import DeRecord
from tenno_ledger.data.wiki import WikiRecord
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    RankUnlock,
    SourceReference,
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
    """Drop wiki records sharing an internal name; return (kept, dropped)."""
    seen: set[str] = set()
    kept: list[WikiRecord] = []
    dropped = 0
    for record in wiki_records:
        if record.internal_name in seen:
            dropped += 1
        else:
            seen.add(record.internal_name)
            kept.append(record)
    return kept, dropped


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
    {"Sentinel", "Kavat", "Kubrow", "Moa", "Hound", "Predasite", "Vulpaphyla"}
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


def normalize_item(
    de: DeRecord,
    wiki: WikiRecord | None,
    policies: Mapping[str, tuple[MasteryKind, int, CreditGate]] | None = None,
    mastery_requirement_overrides: Mapping[str, int] | None = None,
) -> CatalogItem:
    """Combine a DE and Wiki record into a CatalogItem."""
    policy_table = policies if policies is not None else POLICIES
    override_id = f"de:{de.unique_name}"
    mr_override = (
        mastery_requirement_overrides.get(override_id)
        if mastery_requirement_overrides is not None
        else None
    )
    category, subcategory = derive_category(de, wiki)
    try:
        kind, points, gate = policy_table[category]
    except KeyError:
        raise UnknownMasteryPolicy(category) from None
    max_rank = _resolve_max_rank(de, wiki, category)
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
        wiki_external = wiki.link or wiki.name or wiki.internal_name
        external_ids.append(ExternalId("wiki", wiki_external, wiki.name))
    provenance = {"name": SourceReference("de", de.unique_name)} # map of what source provided which field.
    if wiki is not None:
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
    if wiki is not None and wiki.max_rank is not None:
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
    return CatalogItem(
        id=f"de:{de.unique_name}",
        name=_clean_display_name(de.name),
        description=de.description,
        category=category,
        subcategory=subcategory,
        mastery_requirement=mastery_requirement,
        mastery_policy=policy,
        is_mastery_counted=True,
        is_modular=category == "modular",
        wiki_page=wiki_page,
        external_ids=tuple(external_ids),
        provenance=provenance,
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
        case (_, _, t) if t in COMPANION_TYPES:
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
