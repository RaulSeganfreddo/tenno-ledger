from dataclasses import dataclass


@dataclass(frozen=True)
class DeRecord:
    """DE record filtered to catalog-relevant fields."""

    unique_name: str
    name: str
    description: str | None
    mastery_req: int | None
    product_category: str | None
    slot: int | None
    max_level_cap: int | None


def parse_record(raw: dict) -> DeRecord:
    """Build a DeRecord from a raw DE record."""
    return DeRecord(
        unique_name=raw["uniqueName"],
        name=raw["name"],
        description=raw.get("description"),
        mastery_req=_as_optional_int(raw.get("masteryReq")),
        product_category=raw.get("productCategory"),
        slot=_as_optional_int(raw.get("slot")),
        max_level_cap=_as_optional_int(raw.get("maxLevelCap")),
    )


def _as_optional_int(value: object) -> int | None:
    """Return int(value), or None when value is None."""
    if value is None:
        return None
    return int(value)
