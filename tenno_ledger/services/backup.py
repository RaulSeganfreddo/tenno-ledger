import json
from dataclasses import dataclass
from pathlib import Path

from tenno_ledger.db import (
    create_backup,
    export_rows,
    replace_all_progress,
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
from tenno_ledger.models import UserItemProgress
from tenno_ledger.timeutil import is_utc_timestamp, utc_now

EXPORT_SCHEMA_VERSION = 1
EXPORT_APP = "tenno-ledger"
# Far above any real rank, Forma count, or priority. Larger numbers mean a
# damaged file and would overflow the interface or SQLite.
MAX_NUMBER = 1_000_000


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
class RestorePreview:
    total: int
    known: int
    unresolved: int


@dataclass(frozen=True)
class RestoreResult:
    total: int
    known: int
    unresolved: int
    backup_path: Path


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
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def parse_export(text: str) -> list[RestoredItem]:
    """Parse and structurally validate a whole export file.

    Unsupported schema versions, duplicate item IDs, invalid types, and
    invalid timestamps raise ExportParseError before any database write
    can happen.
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
        if schema_version != EXPORT_SCHEMA_VERSION:
            raise JsonShapeError(
                f"unsupported export schema_version {schema_version}, "
                f"expected {EXPORT_SCHEMA_VERSION}"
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
    except JsonShapeError as exc:
        raise ExportParseError(str(exc)) from exc
    seen: set[str] = set()
    restored: list[RestoredItem] = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ExportParseError(f"export.items[{index}] must be an object")
        restored.append(_parse_item(raw, f"export.items[{index}]", seen))
    return restored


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
    items = parse_export(text)
    known_ids = _known_ids(
        connection, {item.progress.item_id for item in items}
    )
    return RestorePreview(
        total=len(items),
        known=len(known_ids),
        unresolved=len(items) - len(known_ids),
    )


def restore_progress(connection, text: str, backups_dir: Path) -> RestoreResult:
    """Replace all personal rows with the validated export contents.

    Semantics are replacement-oriented, never a merge: parse and
    validate the whole file, create a SQLite backup, then replace the
    personal rows in one transaction. Catalog tables and snapshot
    metadata remain unchanged; unknown canonical IDs are preserved.
    """
    items = parse_export(text)
    known_ids = _known_ids(
        connection, {item.progress.item_id for item in items}
    )
    backup_path = create_backup(connection, backups_dir)
    with transaction(connection):
        replace_all_progress(
            connection,
            [
                (item.progress, item.name_hint, item.category_hint)
                for item in items
            ],
        )
    return RestoreResult(
        total=len(items),
        known=len(known_ids),
        unresolved=len(items) - len(known_ids),
        backup_path=backup_path,
    )


def _known_ids(connection, item_ids: set[str]) -> set[str]:
    if not item_ids:
        return set()
    placeholders = ",".join("?" for _ in item_ids)
    rows = connection.execute(
        f"SELECT id FROM catalog_items WHERE id IN ({placeholders})",
        tuple(item_ids),
    ).fetchall()
    return {row["id"] for row in rows}
