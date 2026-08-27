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
class Overrides:
    aliases: tuple[Alias, ...]
    mastery_requirement_overrides: tuple[MasteryRequirementOverride, ...]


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
    return Overrides(
        aliases=aliases,
        mastery_requirement_overrides=mastery_requirement_overrides,
    )
