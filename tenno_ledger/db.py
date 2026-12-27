import re
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from tenno_ledger.mastery import (
    earned_mastery,
    is_mastered,
    maximum_mastery,
    minimum_forma_count,
    progress_violations,
    source_earned,
    source_maximum,
    source_violations,
)
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    MasteryKind,
    MasteryPolicy,
    MasterySourceKind,
    RankUnlock,
    UserItemProgress,
)
from tenno_ledger.timeutil import utc_now

_MIGRATION_NAME = re.compile(r"^(\d+)_[A-Za-z0-9_]+\.sql$")


class DatabaseError(Exception):
    """Database operation failed."""


class MigrationError(DatabaseError):
    """Schema migrations could not be applied."""


class ProgressValidationError(ValueError):
    """A progress write violates the domain Mastery rules."""


def connect(path: Path) -> sqlite3.Connection:
    """Open a thread-owned connection with the required pragmas.

    The connection runs in autocommit mode: every write transaction must
    be opened explicitly with transaction() or the migration scripts.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection):
    """Run a block in one explicit IMMEDIATE transaction.

    A failed commit is rolled back too: SQLite would keep the transaction
    open, and the connection would go on showing what was never saved.
    """
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def create_backup(connection: sqlite3.Connection, backups_dir: Path) -> Path:
    """Back up the live database with Connection.backup().

    Never copy an open database file while another connection may write
    to it. A failed backup must prevent the operation that requested it
    (migration or restore) from starting.
    """
    backups_dir = Path(backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    target_path = backups_dir / f"data-{_backup_timestamp()}.db"
    target = sqlite3.connect(target_path)
    try:
        connection.backup(target)
    finally:
        target.close()
    return target_path


def _backup_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S.%fZ")


def discover_migrations(migrations_dir: Path) -> list[tuple[int, Path]]:
    """List migration files as (version, path) pairs in order.

    Rejects files whose names do not match NNN_name.sql, duplicated
    versions, and version gaps.
    """
    migrations_dir = Path(migrations_dir)
    found: list[tuple[int, Path]] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        match = _MIGRATION_NAME.match(path.name)
        if match is None:
            raise MigrationError(
                f"migration file has an invalid name: {path.name}"
            )
        found.append((int(match.group(1)), path))
    found.sort(key=lambda entry: entry[0])
    versions = [version for version, _ in found]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"duplicate migration versions: {versions}")
    expected = list(range(1, len(versions) + 1))
    if versions != expected:
        raise MigrationError(
            f"migration versions must be contiguous from 1, got {versions}"
        )
    return found


def apply_migrations(
    connection: sqlite3.Connection,
    migrations_dir: Path,
    backups_dir: Path,
) -> list[int]:
    """Apply pending migrations in order and return the applied versions.

    A timestamped backup is created before the first pending migration
    and must succeed or no migration runs. The database stays on the
    last working schema when a migration fails.
    """
    if connection.in_transaction:
        raise MigrationError(
            "cannot apply migrations while a transaction is open"
        )
    applied = _applied_versions(connection)
    migrations = discover_migrations(migrations_dir)
    file_versions = {version for version, _ in migrations}
    unknown = sorted(applied - file_versions)
    if unknown:
        raise MigrationError(
            f"database contains migrations unknown to this build: {unknown}"
        )
    if applied:
        expected = set(range(1, max(applied) + 1))
        if applied != expected:
            raise MigrationError(
                f"applied migrations are out of order: {sorted(applied)}"
            )
    applied_now: list[int] = []
    pending = [(version, path) for version, path in migrations if version not in applied]
    if not pending:
        return applied_now
    create_backup(connection, backups_dir)
    for version, path in pending:
        script = path.read_text(encoding="utf-8")
        try:
            connection.executescript(script)
        except sqlite3.Error as exc:
            if connection.in_transaction:
                connection.rollback()
            raise MigrationError(
                f"migration {version} ({path.name}) failed: {exc}"
            ) from exc
        applied_now.append(version)
    return applied_now


def _applied_versions(connection: sqlite3.Connection) -> set[int]:
    row = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if row is None:
        if _has_any_table(connection):
            raise MigrationError(
                "database has tables but no schema_migrations table"
            )
        return set()
    return {
        result["version"]
        for result in connection.execute(
            "SELECT version FROM schema_migrations"
        )
    }


def _has_any_table(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "LIMIT 1"
    ).fetchone()
    return row is not None


# --- Personal progress operations ------------------------------------------


def upsert_progress(
    connection: sqlite3.Connection,
    progress: UserItemProgress,
    *,
    policy: MasteryPolicy | None = None,
    catalog_item: CatalogItem | None = None,
) -> None:
    """Insert or update one personal progress row after validation.

    policy enables full Mastery validation against the active catalog.
    Without a policy (missing or unresolved catalog identity) the record
    is stored unvalidated by design; basic range checks still apply and
    the UI must mark such items as not validated.
    """
    if progress.highest_credited_rank < 0:
        raise ProgressValidationError(
            f"highest_credited_rank must be non-negative, "
            f"got {progress.highest_credited_rank} on {progress.item_id!r}"
        )
    if progress.forma_count < 0:
        raise ProgressValidationError(
            f"forma_count must be non-negative, "
            f"got {progress.forma_count} on {progress.item_id!r}"
        )
    if policy is not None:
        violations = progress_violations(
            policy,
            highest_credited_rank=progress.highest_credited_rank,
            gilded=progress.gilded,
            forma_count=progress.forma_count,
        )
        if violations:
            detail = "; ".join(
                f"{violation.rule}: {violation.message}"
                for violation in violations
            )
            raise ProgressValidationError(
                f"progress for {progress.item_id!r} violates Mastery rules: {detail}"
            )
    name_hint = catalog_item.name if catalog_item is not None else None
    category_hint = (
        catalog_item.category if catalog_item is not None else None
    )
    connection.execute(
        """
        INSERT INTO user_item_progress (
            item_id, highest_credited_rank, owned, crafted, gilded,
            forma_count, priority, ignored, notes,
            last_known_name, last_known_category, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(item_id) DO UPDATE SET
            highest_credited_rank = excluded.highest_credited_rank,
            owned = excluded.owned,
            crafted = excluded.crafted,
            gilded = excluded.gilded,
            forma_count = excluded.forma_count,
            priority = excluded.priority,
            ignored = excluded.ignored,
            notes = excluded.notes,
            last_known_name = COALESCE(
                excluded.last_known_name, user_item_progress.last_known_name
            ),
            last_known_category = COALESCE(
                excluded.last_known_category, user_item_progress.last_known_category
            ),
            updated_at = excluded.updated_at
        """,
        (
            progress.item_id,
            progress.highest_credited_rank,
            int(progress.owned),
            int(progress.crafted),
            int(progress.gilded),
            progress.forma_count,
            progress.priority,
            int(progress.ignored),
            progress.notes,
            name_hint,
            category_hint,
            utc_now(),
        ),
    )


def set_progress_owned(
    connection: sqlite3.Connection, item_id: str, owned: bool
) -> None:
    """Toggle inventory ownership on an existing progress row.

    Updating ownership alone never needs policy validation, so this
    operation stays valid even for restored rows that currently violate
    Mastery rules.
    """
    connection.execute(
        "UPDATE user_item_progress SET owned = ?, updated_at = ? "
        "WHERE item_id = ?",
        (int(owned), utc_now(), item_id),
    )


def set_progress_ignored(
    connection: sqlite3.Connection, item_id: str, ignored: bool
) -> None:
    """Toggle the ignored flag on an existing progress row."""
    connection.execute(
        "UPDATE user_item_progress SET ignored = ?, updated_at = ? "
        "WHERE item_id = ?",
        (int(ignored), utc_now(), item_id),
    )


def get_progress(
    connection: sqlite3.Connection, item_id: str
) -> UserItemProgress | None:
    row = connection.execute(
        "SELECT * FROM user_item_progress WHERE item_id = ?", (item_id,)
    ).fetchone()
    return _row_to_progress(row) if row is not None else None


def list_progress(connection: sqlite3.Connection) -> list[UserItemProgress]:
    rows = connection.execute(
        "SELECT * FROM user_item_progress ORDER BY item_id"
    ).fetchall()
    return [_row_to_progress(row) for row in rows]


@dataclass(frozen=True)
class ProgressExportRow:
    """One progress row with the identity hints for JSON export."""

    progress: UserItemProgress
    identity_name: str | None
    identity_category: str | None


def export_rows(connection: sqlite3.Connection) -> list[ProgressExportRow]:
    """Progress rows ordered by item_id, hints preferring the catalog.

    The catalog name/category is used when the item resolves; otherwise
    the stored last-known hints are used. Restored unresolved rows carry
    their hints in last_known_name / last_known_category.
    """
    rows = connection.execute(
        """
        SELECT p.*, c.name AS catalog_name, c.category AS catalog_category
        FROM user_item_progress AS p
        LEFT JOIN catalog_items AS c ON c.id = p.item_id
        ORDER BY p.item_id
        """
    ).fetchall()
    result: list[ProgressExportRow] = []
    for row in rows:
        progress = _row_to_progress(row)
        catalog_name = row["catalog_name"]
        catalog_category = row["catalog_category"]
        result.append(
            ProgressExportRow(
                progress=progress,
                identity_name=(
                    catalog_name if catalog_name is not None else row["last_known_name"]
                ),
                identity_category=(
                    catalog_category
                    if catalog_category is not None
                    else row["last_known_category"]
                ),
            )
        )
    return result


def replace_all_progress(
    connection: sqlite3.Connection,
    items: Iterable[tuple[UserItemProgress, str | None, str | None]],
) -> None:
    """Replace every personal row (restore semantics).

    items yields (progress, last_known_name, last_known_category). The
    caller wraps the call in one transaction and creates a backup before
    it. Catalog tables are never touched here.
    """
    connection.execute("DELETE FROM user_item_progress")
    for progress, name_hint, category_hint in items:
        connection.execute(
            """
            INSERT INTO user_item_progress (
                item_id, highest_credited_rank, owned, crafted, gilded,
                forma_count, priority, ignored, notes,
                last_known_name, last_known_category, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                progress.item_id,
                progress.highest_credited_rank,
                int(progress.owned),
                int(progress.crafted),
                int(progress.gilded),
                progress.forma_count,
                progress.priority,
                int(progress.ignored),
                progress.notes,
                name_hint,
                category_hint,
                progress.updated_at,
            ),
        )


def _row_to_progress(row: sqlite3.Row) -> UserItemProgress:
    return UserItemProgress(
        item_id=row["item_id"],
        highest_credited_rank=row["highest_credited_rank"],
        owned=bool(row["owned"]),
        crafted=bool(row["crafted"]),
        gilded=bool(row["gilded"]),
        forma_count=row["forma_count"],
        priority=row["priority"],
        ignored=bool(row["ignored"]),
        notes=row["notes"],
        updated_at=row["updated_at"],
    )


# --- Read-side domain views for the UI -------------------------------------


@dataclass(frozen=True)
class CatalogOverviewRow:
    """One catalog row joined with personal progress, ready to display."""

    item_id: str
    name: str
    category: str | None
    subcategory: str | None
    mastery_kind: str | None
    max_rank: int | None
    points_per_rank: int | None
    credit_gate: str | None
    rank_unlock: str | None
    is_mastery_counted: bool | None
    is_modular: bool | None
    mastery_requirement: int | None
    is_active: bool | None
    unresolved: bool
    has_progress: bool
    highest_credited_rank: int
    owned: bool
    crafted: bool
    gilded: bool
    forma_count: int
    priority: int | None
    ignored: bool
    notes: str | None
    updated_at: str | None
    max_mastery: int
    earned_mastery: int
    mastered: bool | None


_OVERVIEW_PROJECTION = """
    SELECT
        COALESCE(c.id, p.item_id) AS item_id,
        c.name, c.category, c.subcategory, c.mastery_kind, c.max_rank,
        c.points_per_rank, c.credit_gate, c.rank_unlock,
        c.is_mastery_counted, c.is_modular, c.mastery_requirement,
        c.is_active,
        p.highest_credited_rank, p.owned, p.crafted, p.gilded,
        p.forma_count, p.priority, p.ignored, p.notes,
        p.last_known_name, p.last_known_category, p.updated_at
"""


def catalog_overview(connection: sqlite3.Connection) -> list[CatalogOverviewRow]:
    """Rows for the Catalog page.

    Includes every active catalog item (with or without progress), every
    inactive catalog item that still has progress, and every progress
    record whose catalog identity is missing entirely (unresolved).
    """
    rows = connection.execute(
        _OVERVIEW_PROJECTION
        + """
        FROM catalog_items AS c
        LEFT JOIN user_item_progress AS p ON p.item_id = c.id
        WHERE c.is_active = 1
        UNION ALL
        """
        + _OVERVIEW_PROJECTION
        + """
        FROM user_item_progress AS p
        LEFT JOIN catalog_items AS c ON c.id = p.item_id
        WHERE c.id IS NULL OR c.is_active = 0
        """
    ).fetchall()
    overview = [_overview_from_row(row) for row in rows]
    return sorted(
        overview,
        key=lambda row: (row.unresolved, row.name.casefold(), row.item_id),
    )


def get_catalog_overview(
    connection: sqlite3.Connection, item_id: str
) -> CatalogOverviewRow | None:
    """One overview row by canonical item id, or None."""
    for row in catalog_overview(connection):
        if row.item_id == item_id:
            return row
    return None


def catalog_description(connection: sqlite3.Connection, item_id: str) -> str | None:
    """The catalog's description text for one item, or None."""
    row = connection.execute(
        "SELECT description FROM catalog_items WHERE id = ?", (item_id,)
    ).fetchone()
    return None if row is None else row["description"]


def overview_by_external_id(
    connection: sqlite3.Connection, source: str
) -> dict[str, CatalogOverviewRow]:
    """Overview rows keyed by one source's external identifier.

    Unlike catalog_overview(), inactive catalog items are included even
    without progress: their identity and policy are still known.
    """
    rows = connection.execute(
        _OVERVIEW_PROJECTION
        + """
        , e.external_id
        FROM catalog_external_ids AS e
        JOIN catalog_items AS c ON c.id = e.item_id
        LEFT JOIN user_item_progress AS p ON p.item_id = c.id
        WHERE e.source = ?
        """,
        (source,),
    ).fetchall()
    return {row["external_id"]: _overview_from_row(row) for row in rows}


def _overview_from_row(row: sqlite3.Row) -> CatalogOverviewRow:
    policy = _policy_from_row(row)
    has_progress = row["updated_at"] is not None
    rank = 0 if row["highest_credited_rank"] is None else row["highest_credited_rank"]
    if policy is None:
        max_mastery = 0
        earned = 0
        mastered = None
    else:
        max_mastery = maximum_mastery(policy)
        earned = earned_mastery(policy, rank)
        mastered = is_mastered(policy, rank)
    unresolved = row["name"] is None
    display_name = row["name"] or row["last_known_name"] or row["item_id"]
    return CatalogOverviewRow(
        item_id=row["item_id"],
        name=display_name,
        category=row["category"],
        subcategory=row["subcategory"],
        mastery_kind=row["mastery_kind"],
        max_rank=row["max_rank"],
        points_per_rank=row["points_per_rank"],
        credit_gate=row["credit_gate"],
        rank_unlock=row["rank_unlock"],
        is_mastery_counted=None if unresolved else bool(row["is_mastery_counted"]),
        is_modular=None if unresolved else bool(row["is_modular"]),
        mastery_requirement=row["mastery_requirement"],
        is_active=None if unresolved else bool(row["is_active"]),
        unresolved=unresolved,
        has_progress=has_progress,
        highest_credited_rank=rank,
        owned=bool(row["owned"]),
        crafted=bool(row["crafted"]),
        gilded=bool(row["gilded"]),
        forma_count=row["forma_count"] if row["forma_count"] is not None else 0,
        priority=row["priority"],
        ignored=bool(row["ignored"]),
        notes=row["notes"],
        updated_at=row["updated_at"],
        max_mastery=max_mastery,
        earned_mastery=earned,
        mastered=mastered,
    )


def _policy_from_row(row: sqlite3.Row) -> MasteryPolicy | None:
    if row["mastery_kind"] is None:
        return None
    return MasteryPolicy(
        kind=MasteryKind(row["mastery_kind"]),
        max_rank=row["max_rank"],
        points_per_rank=row["points_per_rank"],
        credit_gate=CreditGate(row["credit_gate"]),
        rank_unlock=RankUnlock(row["rank_unlock"]),
    )


@dataclass(frozen=True)
class MasteryTotals:
    """Catalog-wide totals over Mastery-counted equipment.

    The two families of numbers have different scopes, by contract:

    - catalog shape (`catalog_items`, `tracked_items`, `tracked_mastery`)
      describes what the active installed catalog contains;
    - personal totals (`earned_mastery`, `mastered_items`,
      `owned_items`) also cover items that were tombstoned, as long as
      their catalog identity is still known, so progress never silently
      leaves the headline number. `earned_inactive_mastery` and
      `inactive_tracked_items` describe that portion.

    Ignored items are excluded from every aggregate; `ignored_items`
    reports them separately. `remaining_mastery` is always computed
    inside the active catalog.

    The labels used by the UI are "Tracked equipment Mastery" and
    "Remaining Mastery in this catalog": these totals never claim to be
    account Mastery or a distance to the next Mastery Rank.
    """

    catalog_items: int
    tracked_items: int
    tracked_mastery: int
    earned_mastery: int
    earned_inactive_mastery: int
    remaining_mastery: int
    mastered_items: int
    owned_items: int
    ignored_items: int
    inactive_tracked_items: int
    unresolved_items: int


def mastery_totals(connection: sqlite3.Connection) -> MasteryTotals:
    """Compute catalog-wide totals over Mastery-counted equipment.

    Inactive items still carrying progress stay in the earned and
    mastered totals; the active catalog alone defines tracked maximum,
    remaining Mastery, and the Dashboard progress bar. Ignored items are
    skipped here and only surfaced through ``ignored_items``.
    """
    catalog_items = 0
    tracked_items = 0
    tracked_mastery = 0
    earned_active = 0
    earned_inactive = 0
    mastered_items = 0
    owned_items = 0
    inactive_tracked_items = 0
    for row in connection.execute(
        """
        SELECT c.is_active, c.mastery_kind, c.max_rank, c.points_per_rank,
               c.credit_gate, c.rank_unlock, c.is_mastery_counted,
               p.highest_credited_rank, p.owned, p.ignored
        FROM catalog_items AS c
        LEFT JOIN user_item_progress AS p ON p.item_id = c.id
        """
    ):
        active = bool(row["is_active"])
        has_progress = row["highest_credited_rank"] is not None
        if active:
            catalog_items += 1
        if bool(row["ignored"]):
            continue
        if row["owned"] is not None and bool(row["owned"]):
            owned_items += 1
        if not bool(row["is_mastery_counted"]):
            continue
        policy = MasteryPolicy(
            kind=MasteryKind(row["mastery_kind"]),
            max_rank=row["max_rank"],
            points_per_rank=row["points_per_rank"],
            credit_gate=CreditGate(row["credit_gate"]),
            rank_unlock=RankUnlock(row["rank_unlock"]),
        )
        if active:
            tracked_items += 1
            tracked_mastery += maximum_mastery(policy)
        rank = row["highest_credited_rank"] if has_progress else 0
        # A restored rank above the maximum counts as the maximum.
        earned = min(earned_mastery(policy, rank), maximum_mastery(policy))
        if active:
            earned_active += earned
        else:
            earned_inactive += earned
            if has_progress:
                inactive_tracked_items += 1
        if is_mastered(policy, rank) is True:
            mastered_items += 1
    ignored_items = connection.execute(
        "SELECT COUNT(*) AS n FROM user_item_progress WHERE ignored = 1"
    ).fetchone()["n"]
    unresolved = connection.execute(
        """
        SELECT COUNT(*) AS n
        FROM user_item_progress AS p
        LEFT JOIN catalog_items AS c ON c.id = p.item_id
        WHERE c.id IS NULL
        """
    ).fetchone()["n"]
    return MasteryTotals(
        catalog_items=catalog_items,
        tracked_items=tracked_items,
        tracked_mastery=tracked_mastery,
        earned_mastery=earned_active + earned_inactive,
        earned_inactive_mastery=earned_inactive,
        remaining_mastery=tracked_mastery - earned_active,
        mastered_items=mastered_items,
        owned_items=owned_items,
        ignored_items=ignored_items,
        inactive_tracked_items=inactive_tracked_items,
        unresolved_items=unresolved,
    )


def overview_policy(row: CatalogOverviewRow) -> MasteryPolicy | None:
    """The Mastery policy behind an overview row, or None when unresolved."""
    if row.mastery_kind is None:
        return None
    return MasteryPolicy(
        kind=MasteryKind(row.mastery_kind),
        max_rank=row.max_rank if row.max_rank is not None else 0,
        points_per_rank=row.points_per_rank if row.points_per_rank is not None else 0,
        credit_gate=CreditGate(row.credit_gate),
        rank_unlock=RankUnlock(row.rank_unlock),
    )


def hint_catalog_item(row: CatalogOverviewRow) -> CatalogItem | None:
    """A minimal catalog item carrying display hints for progress writes.

    Resolved overview rows come from the active catalog; unresolved rows
    have no catalog identity and therefore no hint item.
    """
    if row.unresolved or row.category is None:
        return None
    policy = overview_policy(row)
    if policy is None:
        return None
    return CatalogItem(
        id=row.item_id,
        name=row.name,
        category=row.category,
        mastery_policy=policy,
        is_mastery_counted=bool(row.is_mastery_counted),
        is_modular=bool(row.is_modular),
        external_ids=(),
        provenance={},
    )


# --- Batch progress operations over the UI's catalog rows -------------------


def set_owned_for_items(
    connection: sqlite3.Connection,
    rows: Iterable[CatalogOverviewRow],
    owned: bool,
) -> None:
    """Set ownership for many catalog rows in one transaction."""
    _set_flag_for_items(connection, rows, "owned", set_progress_owned, owned)


def set_ignored_for_items(
    connection: sqlite3.Connection,
    rows: Iterable[CatalogOverviewRow],
    ignored: bool,
) -> None:
    """Hide many catalog rows from normal tracking, or bring them back."""
    _set_flag_for_items(
        connection, rows, "ignored", set_progress_ignored, ignored
    )


def _set_flag_for_items(
    connection: sqlite3.Connection,
    rows: Iterable[CatalogOverviewRow],
    flag: str,
    update: Callable[[sqlite3.Connection, str, bool], None],
    value: bool,
) -> None:
    """Set one personal flag for many catalog rows in one transaction.

    Rows that already have personal progress only change that flag; rows
    without progress get a minimal valid row carrying the usual identity
    hints. A row that already has the value is not written at all. Whether a row already exists is read back from the database
    rather than taken from the caller's overview snapshot, so a stale
    snapshot can never reset another personal field. Any failure rolls the
    whole selection back.

    The operation opens its own transaction: the caller must not have one
    open. Catalog tables are never touched.
    """
    items = list(rows)
    if not items:
        return
    with transaction(connection):
        for row in items:
            stored = get_progress(connection, row.item_id)
            if stored is None:
                upsert_progress(
                    connection,
                    replace(UserItemProgress(item_id=row.item_id), **{flag: value}),
                    policy=overview_policy(row),
                    catalog_item=hint_catalog_item(row),
                )
            elif getattr(stored, flag) != value:
                update(connection, row.item_id, value)


def mark_items_mastered(
    connection: sqlite3.Connection, rows: Iterable[CatalogOverviewRow]
) -> int:
    """Raise many items to their maximum rank in one transaction.

    Returns how many items changed. Items that cannot earn Mastery and
    unresolved items are skipped: neither has a maximum to reach. Reaching
    the maximum implies the gilding and the Forma that rank requires, so
    both are raised to the minimum the Mastery rules accept; every other
    personal field is kept.
    """
    changed = 0
    with transaction(connection):
        for row in rows:
            policy = overview_policy(row)
            if policy is None or policy.kind is MasteryKind.NONE:
                continue
            changed += raise_credited_rank(
                connection,
                row,
                rank=policy.max_rank,
                forma_count=minimum_forma_count(policy, policy.max_rank),
                gilded=policy.credit_gate is CreditGate.GILDED,
            )
    return changed


@dataclass(frozen=True)
class ProgressTable:
    """A table of personal progress, as the undo history reads it."""

    name: str
    columns: tuple[str, ...]  # the key first, updated_at last


ITEM_PROGRESS = ProgressTable(
    "user_item_progress",
    (
        "item_id",
        "highest_credited_rank",
        "owned",
        "crafted",
        "gilded",
        "forma_count",
        "priority",
        "ignored",
        "notes",
        "last_known_name",
        "last_known_category",
        "updated_at",
    ),
)
SOURCE_PROGRESS = ProgressTable(
    "user_source_progress",
    (
        "source_id",
        "level",
        "steel_path",
        "marked_level",
        "marked_steel_path",
        "last_known_name",
        "last_known_kind",
        "updated_at",
    ),
)

StoredProgress = dict[str, tuple | None]


def read_stored_progress(
    connection: sqlite3.Connection,
    ids: Iterable[str],
    table: ProgressTable = ITEM_PROGRESS,
) -> StoredProgress:
    """The exact stored progress rows, or None for records without one."""
    query = (
        f"SELECT {', '.join(table.columns)} FROM {table.name} "
        f"WHERE {table.columns[0]} = ?"
    )
    stored: StoredProgress = {}
    for record_id in ids:
        row = connection.execute(query, (record_id,)).fetchone()
        stored[record_id] = None if row is None else tuple(row)
    return stored


def same_progress(first: StoredProgress, second: StoredProgress) -> bool:
    """Whether two readings agree on everything but the write time."""

    def values(stored: StoredProgress) -> dict:
        # updated_at is the last column.
        return {key: row and row[:-1] for key, row in stored.items()}

    return values(first) == values(second)


def restore_stored_progress(
    connection: sqlite3.Connection,
    stored: StoredProgress,
    *,
    expected: StoredProgress,
    table: ProgressTable = ITEM_PROGRESS,
) -> bool:
    """Put rows from read_stored_progress() back, in one transaction.

    This is the undo path: rows return byte for byte, and records that had
    no progress row lose the one added since. Only the given records are
    touched. Nothing is written, and the result is False, unless the rows
    still hold the expected values.
    """
    insert = (
        f"INSERT OR REPLACE INTO {table.name} "
        f"({', '.join(table.columns)}) "
        f"VALUES ({', '.join('?' for _ in table.columns)})"
    )
    delete = f"DELETE FROM {table.name} WHERE {table.columns[0]} = ?"
    with transaction(connection):
        current = read_stored_progress(connection, expected, table)
        if not same_progress(current, expected):
            return False
        for record_id, row in stored.items():
            if row is None:
                connection.execute(delete, (record_id,))
            else:
                connection.execute(insert, row)
    return True


def raise_credited_rank(
    connection: sqlite3.Connection,
    row: CatalogOverviewRow,
    *,
    rank: int,
    forma_count: int,
    gilded: bool,
) -> bool:
    """Raise one item's credited rank; return whether a row was written.

    The operation only ever adds: a stored rank that is equal or higher
    leaves the row untouched, Forma and gilding are never reduced, and
    every other personal field keeps the value read back from the
    database. The caller owns the transaction and the backup.
    """
    current = get_progress(connection, row.item_id)
    if current is None:
        current = UserItemProgress(item_id=row.item_id)
    if rank <= current.highest_credited_rank:
        return False
    upsert_progress(
        connection,
        replace(
            current,
            highest_credited_rank=rank,
            forma_count=max(current.forma_count, forma_count),
            gilded=current.gilded or gilded,
        ),
        policy=overview_policy(row),
        catalog_item=hint_catalog_item(row),
    )
    return True


def credited_equipment_mastery(connection: sqlite3.Connection) -> int:
    """Equipment Mastery the game credited, for Account Mastery.

    Unlike mastery_totals() this includes ignored items: ignoring one only
    hides it here. Inactive items count too. A restored rank above the
    item's maximum counts as the maximum.
    """
    total = 0
    for row in connection.execute(
        """
        SELECT c.mastery_kind, c.max_rank, c.points_per_rank,
               c.credit_gate, c.rank_unlock, p.highest_credited_rank
        FROM user_item_progress AS p
        JOIN catalog_items AS c ON c.id = p.item_id
        WHERE c.is_mastery_counted = 1
        """
    ):
        policy = _policy_from_row(row)
        total += min(
            earned_mastery(policy, row["highest_credited_rank"]),
            maximum_mastery(policy),
        )
    return total


def equipment_maximum(connection: sqlite3.Connection) -> int:
    """Mastery of all active counted equipment, ignored items included."""
    return sum(
        maximum_mastery(_policy_from_row(row))
        for row in connection.execute(
            """
            SELECT mastery_kind, max_rank, points_per_rank, credit_gate,
                   rank_unlock
            FROM catalog_items
            WHERE is_mastery_counted = 1 AND is_active = 1
            """
        )
    )


def gilded_item_count(connection: sqlite3.Connection) -> int:
    """Counted items whose credited rank rests on having been gilded."""
    return connection.execute(
        """
        SELECT COUNT(*)
        FROM user_item_progress AS p
        JOIN catalog_items AS c ON c.id = p.item_id
        WHERE c.is_mastery_counted = 1 AND c.credit_gate = ?
          AND p.highest_credited_rank > 0
        """,
        (CreditGate.GILDED.value,),
    ).fetchone()[0]


def unresolved_progress_count(connection: sqlite3.Connection) -> int:
    """Stored ranks and levels that no catalog record can give points to."""
    return connection.execute(
        """
        SELECT (
            SELECT COUNT(*) FROM user_item_progress AS p
            WHERE p.highest_credited_rank > 0
              AND NOT EXISTS (
                  SELECT 1 FROM catalog_items AS c WHERE c.id = p.item_id
              )
        ) + (
            SELECT COUNT(*) FROM user_source_progress AS p
            WHERE (p.level > 0 OR p.marked_level > 0)
              AND NOT EXISTS (
                  SELECT 1 FROM mastery_sources AS s WHERE s.id = p.source_id
              )
        )
        """
    ).fetchone()[0]


# --- Non-item sources of Mastery and the last profile import ----------------


@dataclass(frozen=True)
class SourceOverviewRow:
    """One catalog Mastery source joined with personal progress.

    level and steel_path are what counts everywhere outside the import:
    what an import confirmed, plus what the player marked by hand.
    """

    source_id: str
    kind: MasterySourceKind
    name: str
    group: str
    max_level: int
    points_per_level: int
    is_active: bool
    level: int
    steel_path: bool
    confirmed_level: int
    confirmed_steel_path: bool

    @property
    def level_marked(self) -> bool:
        return self.level > self.confirmed_level

    @property
    def steel_path_marked(self) -> bool:
        return self.steel_path and not self.confirmed_steel_path

    @property
    def is_marked(self) -> bool:
        return self.level_marked or self.steel_path_marked

    @property
    def marked_mastery(self) -> int:
        """The part of earned_mastery that rests on marks alone."""
        return self.earned_mastery - self.confirmed_mastery

    @property
    def confirmed_mastery(self) -> int:
        """What the game reported, without any mark."""
        return source_earned(
            self.kind,
            self.max_level,
            self.points_per_level,
            self.confirmed_level,
            self.confirmed_steel_path,
        )

    @property
    def earned_mastery(self) -> int:
        """Mastery of the source, marks and the Steel Path included."""
        return source_earned(
            self.kind,
            self.max_level,
            self.points_per_level,
            self.level,
            self.steel_path,
        )

    @property
    def steel_path_mastery(self) -> int:
        """The part of earned_mastery that comes from the Steel Path."""
        return self.earned_mastery - source_earned(
            self.kind, self.max_level, self.points_per_level, self.level, False
        )

    @property
    def maximum_mastery(self) -> int:
        return source_maximum(self.kind, self.max_level, self.points_per_level)

    @property
    def remaining_mastery(self) -> int:
        """Mastery still to earn; none from a source the catalog dropped."""
        if not self.is_active:
            return 0
        return self.maximum_mastery - self.earned_mastery


_SOURCE_COLUMNS = """
    s.id, s.kind, s.name, s.group_name, s.max_level, s.points_per_level,
    s.is_active,
    MAX(COALESCE(p.level, 0), COALESCE(p.marked_level, 0)) AS level,
    COALESCE(p.steel_path, 0) OR COALESCE(p.marked_steel_path, 0) AS steel_path,
    COALESCE(p.level, 0) AS confirmed_level,
    COALESCE(p.steel_path, 0) AS confirmed_steel_path
"""


def _source_from_row(row: sqlite3.Row) -> SourceOverviewRow:
    return SourceOverviewRow(
        source_id=row["id"],
        kind=MasterySourceKind(row["kind"]),
        name=row["name"],
        group=row["group_name"],
        max_level=row["max_level"],
        points_per_level=row["points_per_level"],
        is_active=bool(row["is_active"]),
        level=row["level"],
        steel_path=bool(row["steel_path"]),
        confirmed_level=row["confirmed_level"],
        confirmed_steel_path=bool(row["confirmed_steel_path"]),
    )


def source_overview(connection: sqlite3.Connection) -> list[SourceOverviewRow]:
    """Every catalog source with its progress, inactive ones included."""
    return [
        _source_from_row(row)
        for row in connection.execute(
            f"""
            SELECT {_SOURCE_COLUMNS}
            FROM mastery_sources AS s
            LEFT JOIN user_source_progress AS p ON p.source_id = s.id
            ORDER BY s.id
            """
        )
    ]


def sources_by_external_id(
    connection: sqlite3.Connection, source: str
) -> dict[str, SourceOverviewRow]:
    """Source rows keyed by one external identifier, inactive ones included.

    Aliases make several identifiers point to the same row.
    """
    rows = connection.execute(
        f"""
        SELECT e.external_id, {_SOURCE_COLUMNS}
        FROM mastery_source_external_ids AS e
        JOIN mastery_sources AS s ON s.id = e.source_id
        LEFT JOIN user_source_progress AS p ON p.source_id = s.id
        WHERE e.source = ?
        """,
        (source,),
    )
    return {row["external_id"]: _source_from_row(row) for row in rows}


def has_mastery_sources(connection: sqlite3.Connection) -> bool:
    """Whether the installed catalog describes any non-item source."""
    row = connection.execute(
        "SELECT 1 FROM mastery_sources WHERE is_active = 1 LIMIT 1"
    ).fetchone()
    return row is not None


def credited_source_mastery(connection: sqlite3.Connection) -> int:
    """Mastery the game reported for catalog sources, inactive ones included.

    Marks are left out: they are the player's word, not the game's.
    """
    return sum(row.confirmed_mastery for row in source_overview(connection))


def raise_source_progress(
    connection: sqlite3.Connection,
    row: SourceOverviewRow,
    *,
    level: int,
    steel_path: bool,
) -> bool:
    """Raise one source's confirmed progress; return whether it wrote a row.

    Like raise_credited_rank() this only adds: the stored values are read
    again here, a higher level and a set Steel Path are kept. Marks that the
    new values cover disappear. Only the new values are validated, so an odd
    restored row cannot block an import. The caller owns the transaction and
    the backup.
    """
    violations = source_violations(
        row.kind, row.max_level, level=level, steel_path=steel_path
    )
    if violations:
        detail = "; ".join(
            f"{violation.rule}: {violation.message}" for violation in violations
        )
        raise ProgressValidationError(
            f"progress for {row.source_id!r} violates Mastery rules: {detail}"
        )
    stored = _stored_source_values(connection, row.source_id)
    old_level, old_steel_path, marked_level, marked_steel_path = stored
    new_level = max(level, old_level)
    new_steel_path = int(steel_path or old_steel_path)
    values = (
        new_level,
        new_steel_path,
        marked_level if marked_level > new_level else 0,
        0 if new_steel_path else marked_steel_path,
    )
    if values == stored:
        return False
    _write_source_values(
        connection, row.source_id, values, name=row.name, kind=row.kind.value
    )
    return True


def set_source_marks(
    connection: sqlite3.Connection,
    source_id: str,
    *,
    level: int | None = None,
    steel_path: bool | None = None,
) -> bool:
    """Mark one source by hand; return whether anything changed.

    level and steel_path are the state the player wants to see, and None
    keeps what is there. Marking the Steel Path also completes the normal
    mode, and removing that removes the Steel Path too. Only what goes
    beyond confirmed progress is stored, and confirmed progress itself never
    changes here. The operation owns its transaction.
    """
    with transaction(connection):
        if get_profile_import_state(connection) is None:
            raise ProgressValidationError("marks need a profile import first")
        source = connection.execute(
            "SELECT kind, name, max_level, is_active FROM mastery_sources "
            "WHERE id = ?",
            (source_id,),
        ).fetchone()
        if source is None:
            raise ProgressValidationError(f"{source_id!r} is not in the catalog")
        stored = _stored_source_values(connection, source_id)
        confirmed_level, confirmed_steel_path, marked_level, marked_steel_path = (
            stored
        )
        current_level = max(confirmed_level, marked_level)
        current_steel_path = bool(confirmed_steel_path or marked_steel_path)
        new_level = current_level if level is None else level
        if level is None and steel_path:
            new_level = max(new_level, 1)
        new_steel_path = (
            current_steel_path and new_level > 0
            if steel_path is None
            else steel_path
        )
        # Only what this edit sets is validated, so that an odd restored
        # value can still be removed or left alone.
        violations = source_violations(
            MasterySourceKind(source["kind"]),
            source["max_level"],
            level=(
                min(new_level, source["max_level"])
                if new_level == current_level
                else new_level
            ),
            steel_path=bool(steel_path),
        )
        if violations:
            detail = "; ".join(
                f"{violation.rule}: {violation.message}" for violation in violations
            )
            raise ProgressValidationError(
                f"mark for {source_id!r} violates Mastery rules: {detail}"
            )
        if new_level < confirmed_level or (
            confirmed_steel_path and not new_steel_path
        ):
            raise ProgressValidationError(
                f"progress for {source_id!r} that an import confirmed cannot be "
                f"lowered by hand"
            )
        marks = (
            new_level if new_level > confirmed_level else 0,
            int(new_steel_path and not confirmed_steel_path),
        )
        if not source["is_active"] and (
            marks[0] not in (0, marked_level) or marks[1] > marked_steel_path
        ):
            raise ProgressValidationError(
                f"{source_id!r} is no longer in the catalog: its mark can only "
                f"be removed"
            )
        if marks == (marked_level, marked_steel_path):
            return False
        _write_source_values(
            connection,
            source_id,
            (confirmed_level, confirmed_steel_path, *marks),
            name=source["name"],
            kind=source["kind"],
        )
    return True


def remove_source_marks(
    connection: sqlite3.Connection,
    source_id: str,
    *,
    marked_level: int,
    marked_steel_path: bool,
) -> bool:
    """Remove the given marks of one source; never confirmed progress.

    This is what an import does with marks the player chose to drop. A level
    mark that changed since it was listed is kept, and so is a Steel Path
    mark that was not listed, unless no completed level remains under it.
    The caller owns the transaction and the backup.
    """
    stored = _stored_source_values(connection, source_id)
    level, steel_path, old_level_mark, old_steel_path_mark = stored
    level_mark = 0 if old_level_mark == marked_level else old_level_mark
    steel_path_mark = 0 if marked_steel_path else old_steel_path_mark
    if not max(level, level_mark):
        steel_path_mark = 0
    values = (level, steel_path, level_mark, steel_path_mark)
    if values == stored:
        return False
    _write_source_values(connection, source_id, values)
    return True


def _stored_source_values(
    connection: sqlite3.Connection, source_id: str
) -> tuple[int, int, int, int]:
    """level, steel_path, marked_level, marked_steel_path; zeros without a row."""
    row = connection.execute(
        "SELECT level, steel_path, marked_level, marked_steel_path "
        "FROM user_source_progress WHERE source_id = ?",
        (source_id,),
    ).fetchone()
    return (0, 0, 0, 0) if row is None else tuple(row)


def _write_source_values(
    connection: sqlite3.Connection,
    source_id: str,
    values: tuple[int, int, int, int],
    *,
    name: str | None = None,
    kind: str | None = None,
) -> None:
    """Store the four values of one source, deleting a row that holds none.

    Without a name or kind the stored identity hints are kept.
    """
    if not any(values):
        connection.execute(
            "DELETE FROM user_source_progress WHERE source_id = ?", (source_id,)
        )
        return
    connection.execute(
        """
        INSERT INTO user_source_progress (
            source_id, level, steel_path, marked_level, marked_steel_path,
            last_known_name, last_known_kind, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_id) DO UPDATE SET
            level = excluded.level,
            steel_path = excluded.steel_path,
            marked_level = excluded.marked_level,
            marked_steel_path = excluded.marked_steel_path,
            last_known_name = COALESCE(excluded.last_known_name, last_known_name),
            last_known_kind = COALESCE(excluded.last_known_kind, last_known_kind),
            updated_at = excluded.updated_at
        """,
        (source_id, *values, name, kind, utc_now()),
    )


@dataclass(frozen=True)
class SourceMark:
    """The marks of one stored source, known to the catalog or not."""

    source_id: str
    name: str | None
    kind: str | None
    group: str | None
    max_level: int | None
    confirmed_level: int
    confirmed_steel_path: bool
    marked_level: int
    marked_steel_path: bool


def source_marks(connection: sqlite3.Connection) -> list[SourceMark]:
    """Every source with a mark, ordered by source_id."""
    rows = connection.execute(
        """
        SELECT p.source_id, COALESCE(s.name, p.last_known_name) AS name,
               COALESCE(s.kind, p.last_known_kind) AS kind, s.group_name,
               s.max_level, p.level, p.steel_path, p.marked_level,
               p.marked_steel_path
        FROM user_source_progress AS p
        LEFT JOIN mastery_sources AS s ON s.id = p.source_id
        WHERE p.marked_level > 0 OR p.marked_steel_path = 1
        ORDER BY p.source_id
        """
    )
    return [
        SourceMark(
            source_id=row["source_id"],
            name=row["name"],
            kind=row["kind"],
            group=row["group_name"],
            max_level=row["max_level"],
            confirmed_level=row["level"],
            confirmed_steel_path=bool(row["steel_path"]),
            marked_level=row["marked_level"],
            marked_steel_path=bool(row["marked_steel_path"]),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class SourceProgress:
    """One stored source progress row with its identity hints."""

    source_id: str
    level: int
    steel_path: bool
    updated_at: str
    name: str | None
    kind: str | None
    marked_level: int = 0
    marked_steel_path: bool = False


def export_source_rows(connection: sqlite3.Connection) -> list[SourceProgress]:
    """Source progress ordered by source_id, hints preferring the catalog."""
    rows = connection.execute(
        """
        SELECT p.source_id, p.level, p.steel_path, p.marked_level,
               p.marked_steel_path, p.updated_at,
               COALESCE(s.name, p.last_known_name) AS name,
               COALESCE(s.kind, p.last_known_kind) AS kind
        FROM user_source_progress AS p
        LEFT JOIN mastery_sources AS s ON s.id = p.source_id
        ORDER BY p.source_id
        """
    )
    return [
        SourceProgress(
            source_id=row["source_id"],
            level=row["level"],
            steel_path=bool(row["steel_path"]),
            updated_at=row["updated_at"],
            name=row["name"],
            kind=row["kind"],
            marked_level=row["marked_level"],
            marked_steel_path=bool(row["marked_steel_path"]),
        )
        for row in rows
    ]


def replace_all_source_progress(
    connection: sqlite3.Connection, rows: Iterable[SourceProgress]
) -> None:
    """Replace every source progress row (restore semantics).

    The caller owns the transaction and the backup.
    """
    connection.execute("DELETE FROM user_source_progress")
    connection.executemany(
        """
        INSERT INTO user_source_progress (
            source_id, level, steel_path, marked_level, marked_steel_path,
            last_known_name, last_known_kind, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                row.source_id,
                row.level,
                int(row.steel_path),
                row.marked_level,
                int(row.marked_steel_path),
                row.name,
                row.kind,
                row.updated_at,
            )
            for row in rows
        ],
    )


@dataclass(frozen=True)
class ProfileImportState:
    """When the last profile import ran, and what it could not account for."""

    imported_at: str
    unmatched_items: int
    unmatched_sources: int
    unreadable: int


def get_profile_import_state(
    connection: sqlite3.Connection,
) -> ProfileImportState | None:
    row = connection.execute(
        "SELECT imported_at, unmatched_items, unmatched_sources, unreadable "
        "FROM profile_import_state"
    ).fetchone()
    return None if row is None else ProfileImportState(*row)


def replace_profile_import_state(
    connection: sqlite3.Connection, state: ProfileImportState | None
) -> None:
    """Store the single state row, or remove it for None.

    The caller owns the transaction.
    """
    connection.execute("DELETE FROM profile_import_state")
    if state is not None:
        connection.execute(
            "INSERT INTO profile_import_state (id, imported_at, "
            "unmatched_items, unmatched_sources, unreadable) "
            "VALUES (1, ?, ?, ?, ?)",
            (
                state.imported_at,
                state.unmatched_items,
                state.unmatched_sources,
                state.unreadable,
            ),
        )


def latest_snapshot(connection: sqlite3.Connection):
    """The most recently applied catalog snapshot row, or None."""
    return connection.execute(
        "SELECT sha256, schema_version, generated_at, applied_at "
        "FROM catalog_snapshots ORDER BY applied_at DESC LIMIT 1"
    ).fetchone()
