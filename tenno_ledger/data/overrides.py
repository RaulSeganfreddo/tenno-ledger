import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Alias:
    de_external_id: str
    wiki_link: str
    reason: str


@dataclass(frozen=True)
class MasteryRequirementOverride:
    item_id: str
    mastery_requirement: int
    reason: str


@dataclass(frozen=True)
class CreditGateOverride:
    """A reviewed gilding exception for one item."""

    de_external_id: str
    credit_gate: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class ComponentFamily:
    """A modular family: one component earns Mastery, the rest do not.

    The rule is matched by a marker in the DE unique name. Records that
    contain ``mastery_component_marker`` produce catalog items with the
    family policy; every other record of the family is an excluded
    component.
    """

    name: str
    de_path_marker: str
    mastery_component_marker: str
    category: str
    points_per_rank: int
    max_rank: int
    credit_gate: str
    component_reason: str
    evidence: str = ""
    subcategory: str | None = None


@dataclass(frozen=True)
class PathExclusion:
    """A reviewed reason to keep DE records under a path marker out."""

    marker: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class RecordExclusion:
    """A reviewed reason to keep one DE record out."""

    de_external_id: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class WikiClassExclusion:
    """A reviewed reason to keep every Wiki entry of a class out."""

    wiki_class: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class UncountedRecord:
    """A reviewed reason an item stays visible but earns no Mastery."""

    de_external_id: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class UncountedWikiClass:
    """A reviewed reason every Wiki entry of a class earns no Mastery."""

    wiki_class: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class CountedOverride:
    """A reviewed exception that keeps an item Mastery-counted.

    Used when the Wiki ignore flag or a Wiki identity error would
    otherwise drop equipment that does award Mastery.
    """

    de_external_id: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class WikiEntryExclusion:
    """A reviewed reason to keep one Wiki entry out."""

    wiki_internal_name: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class CompanionGildingType:
    """A companion type that must be gilded before it earns Mastery."""

    wiki_type: str
    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class ReviewedItem:
    """Equipment that awards Mastery but exists in no structured source.

    The identifier is a real Digital Extremes unique name. When a source
    starts to ship the record, the build fails so that this entry gets
    removed instead of silently competing with it.
    """

    de_external_id: str
    name: str
    category: str
    points_per_rank: int
    max_rank: int
    credit_gate: str
    reason: str
    evidence: str
    wiki_page: str | None = None


@dataclass(frozen=True)
class UnlinkedRecord:
    """A DE record whose Wiki entry does not carry its identifier.

    The two can then not be matched, and the Public Export alone does not
    state the maximum rank. Only that value is reviewed; everything else
    comes from the DE record. When the Wiki adds the identifier, the build
    fails so that this entry gets removed.
    """

    de_external_id: str
    max_rank: int
    reason: str
    evidence: str
    wiki_page: str | None = None


@dataclass(frozen=True)
class ReviewedIntrinsic:
    """An Intrinsic class; no structured source lists them."""

    identifier: str
    name: str
    group: str
    max_level: int
    points_per_level: int
    reason: str
    evidence: str


@dataclass(frozen=True)
class SourceAlias:
    """An older identifier that stands for the same Mastery source."""

    external_id: str
    target_external_id: str
    reason: str
    evidence: str


@dataclass(frozen=True)
class MissionsWithoutMastery:
    """Missions reviewed as awarding nothing, for one shared reason."""

    identifiers: tuple[str, ...]
    reason: str
    evidence: str


@dataclass(frozen=True)
class StarChartMaximum:
    """The points of all nodes and Junctions, as the game shows them."""

    points: int
    reason: str
    evidence: str


@dataclass(frozen=True)
class Overrides:
    aliases: tuple[Alias, ...] = ()
    mastery_requirement_overrides: tuple[MasteryRequirementOverride, ...] = ()
    credit_gate_overrides: tuple[CreditGateOverride, ...] = ()
    component_families: tuple[ComponentFamily, ...] = ()
    excluded_de_paths: tuple[PathExclusion, ...] = ()
    excluded_de_records: tuple[RecordExclusion, ...] = ()
    uncounted_de_records: tuple[UncountedRecord, ...] = ()
    uncounted_wiki_classes: tuple[UncountedWikiClass, ...] = ()
    counted_overrides: tuple[CountedOverride, ...] = ()
    excluded_wiki_classes: tuple[WikiClassExclusion, ...] = ()
    excluded_wiki_entries: tuple[WikiEntryExclusion, ...] = ()
    gilded_companion_types: tuple[CompanionGildingType, ...] = ()
    reviewed_items: tuple[ReviewedItem, ...] = ()
    unlinked_de_records: tuple[UnlinkedRecord, ...] = ()
    intrinsics: tuple[ReviewedIntrinsic, ...] = ()
    source_aliases: tuple[SourceAlias, ...] = ()
    missions_without_mastery: tuple[MissionsWithoutMastery, ...] = ()
    star_chart_maximum: StarChartMaximum | None = None

    def gilded_types(self) -> frozenset[str]:
        return frozenset(entry.wiki_type.upper() for entry in self.gilded_companion_types)


EMPTY_OVERRIDES = Overrides()


def load_overrides(path: Path) -> Overrides:
    """Load the reviewed override file."""
    data = json.loads(path.read_text())
    schema_version = data.get("schema_version")
    if schema_version != 1:
        raise ValueError(
            f"unsupported overrides schema_version: {schema_version!r}"
        )
    aliases = tuple(
        Alias(
            de_external_id=item["de_external_id"],
            wiki_link=item["wiki_link"],
            reason=item["reason"],
        )
        for item in data.get("aliases", [])
    )
    mastery_requirement_overrides = tuple(
        MasteryRequirementOverride(
            item_id=item["item_id"],
            mastery_requirement=item["mastery_requirement"],
            reason=item["reason"],
        )
        for item in data.get("mastery_requirement_overrides", [])
    )
    credit_gate_overrides = tuple(
        CreditGateOverride(
            de_external_id=item["de_external_id"],
            credit_gate=item["credit_gate"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("credit_gate_overrides", [])
    )
    component_families = tuple(
        ComponentFamily(
            name=item["name"],
            de_path_marker=item["de_path_marker"],
            mastery_component_marker=item["mastery_component_marker"],
            category=item["category"],
            subcategory=item.get("subcategory"),
            points_per_rank=item["points_per_rank"],
            max_rank=item["max_rank"],
            credit_gate=item["credit_gate"],
            component_reason=item["component_reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("component_families", [])
    )
    excluded_de_paths = tuple(
        PathExclusion(
            marker=item["marker"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("excluded_de_paths", [])
    )
    excluded_de_records = tuple(
        RecordExclusion(
            de_external_id=item["de_external_id"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("excluded_de_records", [])
    )
    uncounted_de_records = tuple(
        UncountedRecord(
            de_external_id=item["de_external_id"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("uncounted_de_records", [])
    )
    uncounted_wiki_classes = tuple(
        UncountedWikiClass(
            wiki_class=item["wiki_class"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("uncounted_wiki_classes", [])
    )
    counted_overrides = tuple(
        CountedOverride(
            de_external_id=item["de_external_id"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("counted_overrides", [])
    )
    excluded_wiki_classes = tuple(
        WikiClassExclusion(
            wiki_class=item["wiki_class"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("excluded_wiki_classes", [])
    )
    excluded_wiki_entries = tuple(
        WikiEntryExclusion(
            wiki_internal_name=item["wiki_internal_name"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("excluded_wiki_entries", [])
    )
    gilded_companion_types = tuple(
        CompanionGildingType(
            wiki_type=item["wiki_type"],
            reason=item["reason"],
            evidence=item.get("evidence", ""),
        )
        for item in data.get("gilded_companion_types", [])
    )
    reviewed_items = tuple(
        ReviewedItem(
            de_external_id=item["de_external_id"],
            name=item["name"],
            category=item["category"],
            points_per_rank=item["points_per_rank"],
            max_rank=item["max_rank"],
            credit_gate=item["credit_gate"],
            reason=item["reason"],
            evidence=item["evidence"],
            wiki_page=item.get("wiki_page"),
        )
        for item in data.get("reviewed_items", [])
    )
    unlinked_de_records = tuple(
        UnlinkedRecord(
            de_external_id=item["de_external_id"],
            max_rank=item["max_rank"],
            reason=item["reason"],
            evidence=item["evidence"],
            wiki_page=item.get("wiki_page"),
        )
        for item in data.get("unlinked_de_records", [])
    )
    intrinsics = tuple(
        ReviewedIntrinsic(
            identifier=item["identifier"],
            name=item["name"],
            group=item["group"],
            max_level=item["max_level"],
            points_per_level=item["points_per_level"],
            reason=item["reason"],
            evidence=item["evidence"],
        )
        for item in data.get("intrinsics", [])
    )
    source_aliases = tuple(
        SourceAlias(
            external_id=item["external_id"],
            target_external_id=item["target_external_id"],
            reason=item["reason"],
            evidence=item["evidence"],
        )
        for item in data.get("source_aliases", [])
    )
    missions_without_mastery = tuple(
        MissionsWithoutMastery(
            identifiers=tuple(item["identifiers"]),
            reason=item["reason"],
            evidence=item["evidence"],
        )
        for item in data.get("missions_without_mastery", [])
    )
    raw_maximum = data.get("star_chart_maximum")
    star_chart_maximum = None
    if raw_maximum is not None:
        star_chart_maximum = StarChartMaximum(
            points=raw_maximum["points"],
            reason=raw_maximum["reason"],
            evidence=raw_maximum["evidence"],
        )
    return Overrides(
        aliases=aliases,
        mastery_requirement_overrides=mastery_requirement_overrides,
        credit_gate_overrides=credit_gate_overrides,
        component_families=component_families,
        excluded_de_paths=excluded_de_paths,
        excluded_de_records=excluded_de_records,
        uncounted_de_records=uncounted_de_records,
        uncounted_wiki_classes=uncounted_wiki_classes,
        counted_overrides=counted_overrides,
        excluded_wiki_classes=excluded_wiki_classes,
        excluded_wiki_entries=excluded_wiki_entries,
        gilded_companion_types=gilded_companion_types,
        reviewed_items=reviewed_items,
        unlinked_de_records=unlinked_de_records,
        intrinsics=intrinsics,
        source_aliases=source_aliases,
        missions_without_mastery=missions_without_mastery,
        star_chart_maximum=star_chart_maximum,
    )
