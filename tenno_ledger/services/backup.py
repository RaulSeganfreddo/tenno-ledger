import json
from dataclasses import dataclass
from pathlib import Path

from tenno_ledger.db import (
    ProfileImportState,
    SourceProgress,
    create_backup,
    export_rows,
    export_source_rows,
    get_profile_import_state,
    replace_all_progress,
    replace_all_source_progress,
    replace_profile_import_state,
    transaction,
)
from tenno_ledger.jsonutil import (
    JsonShapeError,
    optional_int,
    optional_str,
    require_bool,
    require_int,
    require_list,
    require_object,
    require_str,
)
from tenno_ledger.models import MasterySourceKind, UserItemProgress
from tenno_ledger.timeutil import is_utc_timestamp, utc_now

EXPORT_SCHEMA_VERSION = 2
# Version 1 holds equipment only; restoring it keeps the source data.
SUPPORTED_SCHEMA_VERSIONS = (1, EXPORT_SCHEMA_VERSION)
EXPORT_APP = "tenno-ledger"
# Far above any real rank, Forma count, or priority. Larger numbers mean a
# damaged file and would overflow the interface or SQLite.
MAX_NUMBER = 1_000_000
# The counts of an import are bounded by the size of the profile file.
MAX_COUNT = 100_000_000


class BackupError(Exception):
    """Personal backup or restore failed."""


class ExportParseError(BackupError):
    """The export file is malformed or unsupported."""


@dataclass(frozen=True)
class RestoredItem:
    progress: UserItemProgress
    name_hint: str | None
    category_hint: str | None


@dataclass(frozen=True)
class ParsedExport:
    """A validated export file.

    sources is None for a version 1 file, which holds no source data at
    all; profile_import is then None too and means nothing.
    """

    items: list[RestoredItem]
    sources: list[SourceProgress] | None = None
    profile_import: ProfileImportState | None = None


@dataclass(frozen=True)
class RestorePreview:
    total: int
    known: int
    unresolved: int
    # None: the file holds no source data, so the stored one is kept.
    sources: int | None = None
    unresolved_sources: int = 0
    profile_imported_at: str | None = None


@dataclass(frozen=True)
class RestoreResult:
    total: int
    known: int
    unresolved: int
    backup_path: Path
    sources: int | None = None
    unresolved_sources: int = 0


def export_progress(connection) -> str:
    """Serialize all personal state into the versioned export format.

    The file contains personal state plus identity hints only, never the
    remote catalog. Order is deterministic by item_id.
    """
    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "app": EXPORT_APP,
        "exported_at": utc_now(),
        "items": [
            {
                "item_id": row.progress.item_id,
                "highest_credited_rank": row.progress.highest_credited_rank,
                "owned": row.progress.owned,
                "crafted": row.progress.crafted,
                "gilded": row.progress.gilded,
                "forma_count": row.progress.forma_count,
                "priority": row.progress.priority,
                "ignored": row.progress.ignored,
                "notes": row.progress.notes,
                "updated_at": row.progress.updated_at,
                "identity_hint": {
                    "name": row.identity_name,
                    "category": row.identity_category,
                },
            }
            for row in export_rows(connection)
        ],
        "sources": [
            {
                "source_id": row.source_id,
                "level": row.level,
                "steel_path": row.steel_path,
                "marked_level": row.marked_level,
                "marked_steel_path": row.marked_steel_path,
                "updated_at": row.updated_at,
                "identity_hint": {"name": row.name, "kind": row.kind},
            }
            for row in export_source_rows(connection)
        ],
        "profile_import": _state_to_dict(get_profile_import_state(connection)),
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _state_to_dict(state: ProfileImportState | None) -> dict | None:
    if state is None:
        return None
    return {
        "imported_at": state.imported_at,
        "unmatched_items": state.unmatched_items,
        "unmatched_sources": state.unmatched_sources,
        "unreadable": state.unreadable,
    }


def parse_export(text: str) -> ParsedExport:
    """Parse and structurally validate a whole export file.

    Unsupported schema versions, duplicate item or source IDs, invalid
    types, invalid timestamps, and invalid ranges raise ExportParseError
    before any database write can happen.
    """
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError) as exc:
        # Also numbers with thousands of digits and extreme nesting.
        raise ExportParseError(f"export is not valid JSON: {exc}") from exc
    try:
        if not isinstance(payload, dict):
            raise JsonShapeError("export root must be an object")
        schema_version = require_int(
            payload, "schema_version", "export"
        )
        if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise JsonShapeError(
                f"unsupported export schema_version {schema_version}, "
                f"expected one of {SUPPORTED_SCHEMA_VERSIONS}"
            )
        app = require_str(payload, "app", "export")
        if app != EXPORT_APP:
            raise JsonShapeError(
                f"export app {app!r} is not {EXPORT_APP!r}"
            )
        exported_at = require_str(payload, "exported_at", "export")
        if not is_utc_timestamp(exported_at):
            raise JsonShapeError(
                f"export.exported_at {exported_at!r} is not a UTC timestamp"
            )
        raw_items = require_list(payload, "items", "export")
        raw_sources = None
        raw_state = None
        if schema_version == EXPORT_SCHEMA_VERSION:
            raw_sources = require_list(payload, "sources", "export")
            # Null is a valid value, a missing key is a damaged file.
            if "profile_import" not in payload:
                raise JsonShapeError("export.profile_import is missing")
            raw_state = payload["profile_import"]
    except JsonShapeError as exc:
        raise ExportParseError(str(exc)) from exc
    seen: set[str] = set()
    restored: list[RestoredItem] = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ExportParseError(f"export.items[{index}] must be an object")
        restored.append(_parse_item(raw, f"export.items[{index}]", seen))
    if raw_sources is None:
        return ParsedExport(items=restored)
    seen_sources: set[str] = set()
    sources: list[SourceProgress] = []
    for index, raw in enumerate(raw_sources):
        if not isinstance(raw, dict):
            raise ExportParseError(f"export.sources[{index}] must be an object")
        sources.append(
            _parse_source(raw, f"export.sources[{index}]", seen_sources)
        )
    return ParsedExport(
        items=restored,
        sources=sources,
        profile_import=_parse_state(raw_state, "export.profile_import"),
    )


def _parse_source(raw: dict, ctx: str, seen: set[str]) -> SourceProgress:
    try:
        source_id = require_str(raw, "source_id", ctx)
        if source_id in seen:
            raise ExportParseError(f"duplicate source_id {source_id!r}")
        seen.add(source_id)
        level = require_int(raw, "level", ctx, minimum=0)
        steel_path = require_bool(raw, "steel_path", ctx)
        # Optional: exports of unreleased builds have no marks.
        marked_level = 0
        if "marked_level" in raw:
            marked_level = require_int(raw, "marked_level", ctx, minimum=0)
        marked_steel_path = False
        if "marked_steel_path" in raw:
            marked_steel_path = require_bool(raw, "marked_steel_path", ctx)
        updated_at = require_str(raw, "updated_at", ctx)
        name = None
        kind = None
        if raw.get("identity_hint") is not None:
            hint = require_object(raw, "identity_hint", ctx)
            name = optional_str(hint, "name", f"{ctx}.identity_hint")
            kind = optional_str(hint, "kind", f"{ctx}.identity_hint")
    except JsonShapeError as exc:
        raise ExportParseError(str(exc)) from exc
    for field, number in (("level", level), ("marked_level", marked_level)):
        if number > MAX_NUMBER:
            raise ExportParseError(f"{ctx}.{field} is out of range")
    if steel_path and level == 0:
        raise ExportParseError(f"{ctx}.steel_path needs a completed level")
    if marked_steel_path and level == 0 and marked_level == 0:
        raise ExportParseError(
            f"{ctx}.marked_steel_path needs a completed or marked level"
        )
    if not is_utc_timestamp(updated_at):
        raise ExportParseError(
            f"{ctx}.updated_at {updated_at!r} is not a UTC timestamp"
        )
    for value in (source_id, name, kind):
        if value is not None and not _is_storable(value):
            raise ExportParseError(f"{ctx} contains text that is not valid Unicode")
    return SourceProgress(
        source_id=source_id,
        level=level,
        steel_path=steel_path,
        updated_at=updated_at,
        name=name,
        kind=kind,
        # A mark that repeats confirmed progress is dropped.
        marked_level=marked_level if marked_level > level else 0,
        marked_steel_path=marked_steel_path and not steel_path,
    )


def _parse_state(raw, ctx: str) -> ProfileImportState | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ExportParseError(f"{ctx} must be an object or null")
    try:
        imported_at = require_str(raw, "imported_at", ctx)
        counts = {
            field: require_int(raw, field, ctx, minimum=0)
            for field in ("unmatched_items", "unmatched_sources", "unreadable")
        }
    except JsonShapeError as exc:
        raise ExportParseError(str(exc)) from exc
    if not is_utc_timestamp(imported_at):
        raise ExportParseError(
            f"{ctx}.imported_at {imported_at!r} is not a UTC timestamp"
        )
    for field, number in counts.items():
        if number > MAX_COUNT:
            raise ExportParseError(f"{ctx}.{field} is out of range")
    return ProfileImportState(imported_at=imported_at, **counts)


def _parse_item(raw: dict, ctx: str, seen: set[str]) -> RestoredItem:
    try:
        item_id = require_str(raw, "item_id", ctx)
        if item_id in seen:
            raise ExportParseError(f"duplicate item_id {item_id!r}")
        seen.add(item_id)
        rank = require_int(raw, "highest_credited_rank", ctx, minimum=0)
        owned = require_bool(raw, "owned", ctx)
        crafted = require_bool(raw, "crafted", ctx)
        gilded = require_bool(raw, "gilded", ctx)
        forma_count = require_int(raw, "forma_count", ctx, minimum=0)
        priority = optional_int(raw, "priority", ctx)
        ignored = require_bool(raw, "ignored", ctx)
        notes = optional_str(raw, "notes", ctx)
        updated_at = require_str(raw, "updated_at", ctx)
    except JsonShapeError as exc:
        raise ExportParseError(str(exc)) from exc
    for field, number in (
        ("highest_credited_rank", rank),
        ("forma_count", forma_count),
        ("priority", priority or 0),
    ):
        if abs(number) > MAX_NUMBER:
            raise ExportParseError(f"{ctx}.{field} is out of range")
    if not is_utc_timestamp(updated_at):
        raise ExportParseError(
            f"{ctx}.updated_at {updated_at!r} is not a UTC timestamp"
        )
    name_hint: str | None = None
    category_hint: str | None = None
    if raw.get("identity_hint") is not None:
        try:
            hint = require_object(raw, "identity_hint", ctx)
            name_hint = optional_str(hint, "name", f"{ctx}.identity_hint")
            category_hint = optional_str(
                hint, "category", f"{ctx}.identity_hint"
            )
        except JsonShapeError as exc:
            raise ExportParseError(str(exc)) from exc
    for value in (item_id, notes, name_hint, category_hint):
        if value is not None and not _is_storable(value):
            raise ExportParseError(f"{ctx} contains text that is not valid Unicode")
    progress = UserItemProgress(
        item_id=item_id,
        highest_credited_rank=rank,
        owned=owned,
        crafted=crafted,
        gilded=gilded,
        forma_count=forma_count,
        priority=priority,
        ignored=ignored,
        notes=notes,
        updated_at=updated_at,
    )
    return RestoredItem(
        progress=progress, name_hint=name_hint, category_hint=category_hint
    )


def _is_storable(text: str) -> bool:
    """Whether SQLite can store the text; JSON allows half a surrogate pair."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def preview_restore(connection, text: str) -> RestorePreview:
    """Count known and unresolved IDs without writing anything."""
    return _preview(connection, parse_export(text))


def restore_progress(connection, text: str, backups_dir: Path) -> RestoreResult:
    """Replace all personal rows with the validated export contents.

    Semantics are replacement-oriented, never a merge: parse and
    validate the whole file, create a SQLite backup, then replace the
    personal rows in one transaction. A version 1 file replaces only the
    equipment rows. Catalog tables and snapshot metadata remain unchanged;
    unknown canonical IDs are preserved.
    """
    parsed = parse_export(text)
    preview = _preview(connection, parsed)
    backup_path = create_backup(connection, backups_dir)
    with transaction(connection):
        replace_all_progress(
            connection,
            [
                (item.progress, item.name_hint, item.category_hint)
                for item in parsed.items
            ],
        )
        if parsed.sources is not None:
            replace_all_source_progress(connection, parsed.sources)
            replace_profile_import_state(connection, parsed.profile_import)
    return RestoreResult(
        total=preview.total,
        known=preview.known,
        unresolved=preview.unresolved,
        backup_path=backup_path,
        sources=preview.sources,
        unresolved_sources=preview.unresolved_sources,
    )


def _preview(connection, parsed: ParsedExport) -> RestorePreview:
    """Count the file's records, known and unresolved.

    Levels are not compared with the installed catalog: a backup must stay
    restorable after the catalog changes. What kind of source an ID names
    never changes, so a Steel Path on an Intrinsic is a damaged file.
    """
    item_ids = {
        row["id"] for row in connection.execute("SELECT id FROM catalog_items")
    }
    total = len(parsed.items)
    known = sum(item.progress.item_id in item_ids for item in parsed.items)
    if parsed.sources is None:
        return RestorePreview(total=total, known=known, unresolved=total - known)
    kinds = {
        row["id"]: row["kind"]
        for row in connection.execute("SELECT id, kind FROM mastery_sources")
    }
    for source in parsed.sources:
        if (
            source.steel_path or source.marked_steel_path
        ) and kinds.get(source.source_id) == MasterySourceKind.INTRINSIC:
            raise ExportParseError(
                f"source {source.source_id!r}: an Intrinsic has no Steel Path"
            )
    state = parsed.profile_import
    return RestorePreview(
        total=total,
        known=known,
        unresolved=total - known,
        sources=len(parsed.sources),
        unresolved_sources=sum(
            source.source_id not in kinds for source in parsed.sources
        ),
        profile_imported_at=None if state is None else state.imported_at,
    )
