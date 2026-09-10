import bisect
from dataclasses import dataclass
import re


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
    ignore_in_mastery_count: bool | None = None


_KEY_OPEN = re.compile(
    r'^(\t+)(?:\["((?:[^"\\]|\\.)+)"\]|\[\'((?:[^\'\\]|\\.)+)\'\]|([A-Za-z_]\w*))\s*=\s*\{\s*$',
    re.M,
)
_INTERNAL_NAME_LINE = re.compile(
    r'^(\t+)InternalName\s*=\s*"((?:[^"\\]|\\.)+)"', re.M
)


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
        ignore_in_mastery_count=_as_optional_bool(
            fields.get("_IgnoreInMasteryCount")
        ),
    )


def parse_module(lua: str) -> list[WikiRecord]:
    """Extract all WikiRecords with an InternalName from module Lua source."""
    opens = list(_KEY_OPEN.finditer(lua))
    positions = [opening.start() for opening in opens]
    records: list[WikiRecord] = []
    seen: set[tuple[str, int]] = set()
    for match in _INTERNAL_NAME_LINE.finditer(lua):
        internal_name = match.group(2)
        entry_depth = len(match.group(1)) - 1
        idx = bisect.bisect_right(positions, match.start()) - 1
        while idx >= 0 and len(opens[idx].group(1)) != entry_depth:
            idx -= 1
        if idx < 0:
            continue
        last = opens[idx]
        key = last.group(2) or last.group(3) or last.group(4)
        if (key, entry_depth) in seen:
            continue
        seen.add((key, entry_depth))
        end = len(lua)
        for later_idx in range(idx + 1, len(opens)):
            later = opens[later_idx]
            if len(later.group(1)) == entry_depth:
                end = later.start()
                break
        entry = lua[last.end():end]
        fields = dict(
            re.findall(rf'^\t{{{entry_depth + 1}}}(\w+)\s*=\s*(.*)$', entry, re.M)
        )
        cleaned = {name: _clean_lua_value(value) for name, value in fields.items()}
        records.append(
            WikiRecord(
                internal_name=internal_name,
                name=_as_optional_str(cleaned.get("Name")),
                link=_as_optional_str(cleaned.get("Link")),
                family=_as_optional_str(cleaned.get("Family")),
                class_=_as_optional_str(cleaned.get("Class")),
                slot=_as_optional_str(cleaned.get("Slot")),
                type=_as_optional_str(cleaned.get("Type")),
                mastery=_as_optional_int(cleaned.get("Mastery")),
                max_rank=_as_optional_int(cleaned.get("MaxRank")),
                ignore_in_mastery_count=_as_optional_bool(
                    cleaned.get("_IgnoreInMasteryCount")
                ),
            )
        )
    return records


def _clean_lua_value(value: str) -> str:
    value = value.rstrip()
    if value.endswith(","):
        value = value[:-1]
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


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


def _as_optional_bool(value: object) -> bool | None:
    """Return a Lua boolean, or None when the field is absent."""
    if value is None:
        return None
    text = str(value).strip().strip('"').casefold()
    if text == "true":
        return True
    if text == "false":
        return False
    return None
