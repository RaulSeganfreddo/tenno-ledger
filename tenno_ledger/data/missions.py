"""Combine the Star Chart sources and the reviewed entries.

ExportRegions says which nodes exist, the Wiki module names them and gives
their points, and the reviewed overrides cover what neither states. The
functions do no I/O and collect every problem instead of stopping at the
first, so the builder (which rejects the catalog on any problem) and the
report tool apply the same rules.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace

from tenno_ledger.data.overrides import Overrides
from tenno_ledger.data.public_export import RegionRecord
from tenno_ledger.data.wiki import MissionRecord
from tenno_ledger.models import (
    ExternalId,
    MasterySource,
    MasterySourceKind,
    SourceReference,
)

JUNCTION_TYPE = "Solar Rail Junction"
# For a reviewed mission that no source places in a star system.
UNKNOWN_GROUP = "Unknown"


@dataclass(frozen=True)
class MasterySourceBuild:
    """The sources sorted by id, and why they cannot be trusted if so."""

    sources: tuple[MasterySource, ...]
    problems: tuple[str, ...]


def star_chart_points(sources: Iterable[MasterySource]) -> int:
    """The points of all nodes and Junctions, without the Steel Path."""
    return sum(
        source.points_per_level
        for source in sources
        if source.kind is not MasterySourceKind.INTRINSIC
    )


def intrinsic_sources(overrides: Overrides) -> tuple[MasterySource, ...]:
    """The reviewed Intrinsics alone, for a build without Star Chart input."""
    return _sorted(
        _source(
            entry.identifier,
            MasterySourceKind.INTRINSIC,
            entry.name,
            entry.group,
            entry.max_level,
            entry.points_per_level,
            "reviewed",
        )
        for entry in overrides.intrinsics
    )


def build_mastery_sources(
    regions: Iterable[RegionRecord],
    missions: Iterable[MissionRecord],
    overrides: Overrides,
) -> MasterySourceBuild:
    """Build every node, Junction, and Intrinsic, and list what is wrong."""
    problems: list[str] = []
    region_by_id = {region.unique_name: region for region in regions}
    rows: dict[str, list[MissionRecord]] = {}
    for record in missions:
        if record.internal_name is not None:
            rows.setdefault(record.internal_name, []).append(record)
        elif record.mastery_exp:
            problems.append(
                f"mission {record.name!r} awards {record.mastery_exp} points "
                "but has no identifier"
            )

    sources: dict[str, MasterySource] = {}  # by identifier
    for identifier, records in rows.items():
        if len(records) > 1 and any(record.mastery_exp for record in records):
            problems.append(
                f"{identifier} is shared by {len(records)} Wiki rows that do "
                "not all award zero points"
            )
        record = records[0]
        kind = (
            MasterySourceKind.JUNCTION
            if record.type == JUNCTION_TYPE
            else MasterySourceKind.NODE
        )
        if (
            kind is MasterySourceKind.NODE
            and record.mastery_exp
            and identifier not in region_by_id
        ):
            problems.append(
                f"node {identifier} ({record.name}) awards points but is not "
                "in ExportRegions"
            )
        sources[identifier] = _source(
            identifier,
            kind,
            record.name,
            record.planet,
            1,
            record.mastery_exp,
            "wiki",
        )

    reviewed = Counter(
        identifier
        for entry in overrides.missions_without_mastery
        for identifier in entry.identifiers
    )
    for identifier, count in reviewed.items():
        if count > 1:
            problems.append(
                f"{identifier} is listed {count} times in missions_without_mastery"
            )
        if identifier in rows:
            # The Wiki record wins, as long as it agrees on zero points.
            if any(record.mastery_exp for record in rows[identifier]):
                problems.append(
                    f"{identifier} is reviewed as awarding nothing, but the "
                    "Wiki lists it with points"
                )
            continue
        region = region_by_id.get(identifier)
        sources[identifier] = _source(
            identifier,
            MasterySourceKind.NODE,
            region.name if region else identifier,
            region.system_name if region else UNKNOWN_GROUP,
            1,
            0,
            "reviewed",
            # Only the points are reviewed when ExportRegions names the node.
            text_origin="de" if region else "reviewed",
        )

    for identifier, region in sorted(region_by_id.items()):
        if identifier not in rows and identifier not in reviewed:
            problems.append(
                f"ExportRegions node {identifier} ({region.name}, "
                f"{region.system_name}) is neither in the Wiki module nor in "
                "missions_without_mastery"
            )

    record_ids = rows.keys() | region_by_id.keys()
    for source in intrinsic_sources(overrides):
        identifier = source.external_ids[0].external_id
        if identifier in record_ids or identifier in sources:
            problems.append(
                f"reviewed Intrinsic {identifier} also exists as another source"
            )
        else:
            sources[identifier] = source

    taken = record_ids | sources.keys()
    for alias in overrides.source_aliases:
        if alias.external_id in taken:
            problems.append(
                f"alias {alias.external_id} also exists as another source"
            )
        elif alias.target_external_id not in sources:
            problems.append(
                f"alias {alias.external_id} points to "
                f"{alias.target_external_id}, which does not exist"
            )
        else:
            target = sources[alias.target_external_id]
            sources[alias.target_external_id] = replace(
                target,
                external_ids=(
                    *target.external_ids,
                    ExternalId("de", alias.external_id),
                ),
            )
            taken.add(alias.external_id)

    total = star_chart_points(sources.values())
    maximum = overrides.star_chart_maximum
    if maximum is None:
        problems.append("there is no reviewed star_chart_maximum")
    elif total != maximum.points:
        problems.append(
            f"nodes and Junctions add up to {total} points, but the reviewed "
            f"maximum is {maximum.points}; review the sources and the maximum"
        )
    return MasterySourceBuild(
        sources=_sorted(sources.values()),
        problems=tuple(_printable(problem) for problem in problems),
    )


def _printable(text: str) -> str:
    """Escape control characters: problems quote sources and reach a terminal."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _source(
    identifier: str,
    kind: MasterySourceKind,
    name: str,
    group: str,
    max_level: int,
    points_per_level: int,
    origin: str,
    *,
    text_origin: str | None = None,
) -> MasterySource:
    text_reference = SourceReference(text_origin or origin, identifier)
    return MasterySource(
        id=f"de:{identifier}",
        kind=kind,
        name=name,
        group=group,
        max_level=max_level,
        points_per_level=points_per_level,
        external_ids=(ExternalId("de", identifier),),
        provenance={
            "name": text_reference,
            "group": text_reference,
            "points_per_level": SourceReference(origin, identifier),
        },
    )


def _sorted(sources: Iterable[MasterySource]) -> tuple[MasterySource, ...]:
    return tuple(sorted(sources, key=lambda source: source.id))
