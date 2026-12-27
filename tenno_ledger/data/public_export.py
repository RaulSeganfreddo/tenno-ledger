from dataclasses import dataclass

from tenno_ledger.jsonutil import require_str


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


@dataclass(frozen=True)
class RegionRecord:
    """One Star Chart node of ExportRegions, which carries no points."""

    unique_name: str
    name: str
    system_name: str


def parse_region(raw: dict) -> RegionRecord:
    """Build a RegionRecord; a missing or mistyped field is an error."""
    return RegionRecord(
        unique_name=require_str(raw, "uniqueName", "region"),
        name=require_str(raw, "name", "region"),
        system_name=require_str(raw, "systemName", "region"),
    )


def _as_optional_int(value: object) -> int | None:
    """Return int(value), or None when value is None."""
    if value is None:
        return None
    return int(value)
