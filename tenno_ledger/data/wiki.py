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


@dataclass(frozen=True)
class MissionRecord:
    """One row of the MissionDetails table of Module:Missions/data."""

    internal_name: str | None  # None when the row carries no identifier
    name: str
    planet: str
    type: str
    mastery_exp: int


class MissionModuleError(ValueError):
    """The mission module cannot be read completely."""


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


_MISSIONS_OPEN = re.compile(
    r'^[ \t]*\["MissionDetails"\][ \t]*=[ \t]*(?=\{)', re.M
)
# Only the Lua a data table needs. Anything else stops the parser.
_LUA_TOKEN = re.compile(
    r"(?P<space>\s+)"
    r"|(?P<comment>--\[(?P<level>=*)\[.*?\](?P=level)\]|--(?!\[=*\[)[^\n]*)"
    # Possessive, so that a very long string costs no backtracking memory.
    r"""|(?P<string>"[^"\\\n]*+(?:\\.[^"\\\n]*+)*+\""""
    r"""|'[^'\\\n]*+(?:\\.[^'\\\n]*+)*+')"""
    r"|(?P<number>-?\d+(?:\.\d+)?(?![\w.]))"
    r"|(?P<word>[A-Za-z_]\w*)"
    r"|(?P<punct>[{}\[\]=,])",
    re.S,
)
_LUA_ESCAPES = {"\\": "\\", '"': '"', "'": "'", "n": "\n", "t": "\t"}


class _LuaReader:
    """Read the tokens of a Lua table, skipping spaces and comments."""

    def __init__(self, text: str, position: int) -> None:
        self._text = text
        self._position = position

    def error(self, message: str) -> MissionModuleError:
        line = self._text.count("\n", 0, self._position) + 1
        return MissionModuleError(f"line {line}: {message}")

    def next(self) -> tuple[str, str]:
        """Return (kind, text) of the next meaningful token."""
        while self._position < len(self._text):
            match = _LUA_TOKEN.match(self._text, self._position)
            if match is None:
                raise self.error("unexpected Lua syntax")
            self._position = match.end()
            if match.lastgroup not in ("space", "comment"):
                return match.lastgroup, match.group()
        raise self.error("the module ends inside the MissionDetails table")

    def expect(self, punctuation: str) -> None:
        text = self.next()[1]
        if text != punctuation:
            raise self.error(f"expected {punctuation!r}, got {text[:40]!r}")

    def value(self) -> tuple[str, str]:
        """Read one field value; a nested table is skipped as a whole."""
        kind, text = self.next()
        if kind in ("string", "number") or text in ("true", "false"):
            return kind, text
        if text != "{":
            raise self.error(f"unexpected field value {text[:40]!r}")
        depth = 1
        while depth:
            token = self.next()[1]
            depth += (token == "{") - (token == "}")
        return "table", "{"


def parse_missions(lua: str) -> list[MissionRecord]:
    """Read every row of the MissionDetails table, or fail.

    Points are summed against a reviewed maximum and a missing row would
    make a completed mission unknown, so nothing is skipped: every element
    of the table must be a complete row. Commented-out rows are not part
    of the table.
    """
    opens = list(_MISSIONS_OPEN.finditer(lua))
    if len(opens) != 1:
        raise MissionModuleError(
            f"expected one MissionDetails table, found {len(opens)}"
        )
    reader = _LuaReader(lua, opens[0].end())
    reader.expect("{")
    records: list[MissionRecord] = []
    while True:
        text = reader.next()[1]
        if text == "}":
            break
        if text != "{":
            raise reader.error(f"expected a mission row, got {text[:40]!r}")
        records.append(_mission_row(reader))
        separator = reader.next()[1]
        if separator == "}":
            break
        if separator != ",":
            raise reader.error(f"expected ',' after a row, got {separator[:40]!r}")
    # A stray closing brace would end the table early and drop the rows
    # after it: what follows the table must not look like another row.
    kind, text = reader.next()
    if text == ",":
        kind, text = reader.next()
    if kind != "word" and text not in ("}", "["):
        raise reader.error("the MissionDetails table ends before its last row")
    if not records:
        raise MissionModuleError("the MissionDetails table has no rows")
    return records


def _mission_row(reader: _LuaReader) -> MissionRecord:
    """Read one row whose opening brace was already consumed."""
    fields: dict[str, tuple[str, str]] = {}
    while True:
        kind, key = reader.next()
        if key == "}":
            break
        if kind != "word":
            raise reader.error(f"expected a field name, got {key[:40]!r}")
        reader.expect("=")
        if key in fields:
            raise reader.error(f"field {key} appears twice in one row")
        fields[key] = reader.value()
        separator = reader.next()[1]
        if separator == "}":
            break
        if separator != ",":
            raise reader.error(f"expected ',' after {key}, got {separator[:40]!r}")

    def string(key: str) -> str:
        kind, text = fields.get(key, ("missing", ""))
        if kind != "string":
            raise reader.error(f"a mission row needs a string {key}")

        def unescape(match: re.Match) -> str:
            if match.group(1) not in _LUA_ESCAPES:
                raise reader.error(f"unsupported escape in {key}")
            return _LUA_ESCAPES[match.group(1)]

        return re.sub(r"\\(.)", unescape, text[1:-1], flags=re.S)

    def required_string(key: str) -> str:
        value = string(key)
        if not value:
            raise reader.error(f"a mission row has an empty {key}")
        return value

    name = required_string("Name")
    kind, points = fields.get("MasteryExp", ("missing", ""))
    if kind != "number" or re.fullmatch(r"[0-9]{1,9}", points) is None:
        raise reader.error(f"mission {name!r} needs a non-negative integer MasteryExp")
    internal_name = string("InternalName") if "InternalName" in fields else ""
    return MissionRecord(
        internal_name=internal_name or None,
        name=name,
        planet=required_string("Planet"),
        type=required_string("Type"),
        mastery_exp=int(points),
    )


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
