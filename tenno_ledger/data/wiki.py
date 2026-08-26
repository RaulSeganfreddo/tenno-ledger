from dataclasses import dataclass


@dataclass(frozen=True)
class WikiRecord:
    """Wiki module entry with catalog-relevant fields."""

    internal_name: str
    name: str | None
    link: str | None
    family: str | None
    class_: str | None
    slot: str | None
    type: str | None
    mastery: int | None
    max_rank: int | None


def parse_extract(raw: dict) -> WikiRecord:
    """Build a WikiRecord from a wiki extract dict."""
    fields = raw.get("fields") or {}
    internal_name = fields.get("InternalName")
    if not internal_name:
        raise ValueError(f"wiki extract missing InternalName: {raw.get('module_key')!r}")
    return WikiRecord(
        internal_name=internal_name,
        name=_as_optional_str(fields.get("Name")),
        link=_as_optional_str(fields.get("Link")),
        family=_as_optional_str(fields.get("Family")),
        class_=_as_optional_str(fields.get("Class")),
        slot=_as_optional_str(fields.get("Slot")),
        type=_as_optional_str(fields.get("Type")),
        mastery=_as_optional_int(fields.get("Mastery")),
        max_rank=_as_optional_int(fields.get("MaxRank")),
    )


def _as_optional_str(value: object) -> str | None:
    """Return str(value), or None when value is None."""
    if value is None:
        return None
    return str(value)


def _as_optional_int(value: object) -> int | None:
    """Return int(value), or None when value is None."""
    if value is None:
        return None
    return int(value)
