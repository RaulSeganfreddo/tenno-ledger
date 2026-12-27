import hashlib
import importlib.resources
import json
from dataclasses import dataclass

from tenno_ledger.db import transaction
from tenno_ledger.models import CatalogItem, MasterySource
from tenno_ledger.snapshot import (
    ReductionReview,
    Snapshot,
    SnapshotParseError,
    deserialize_snapshot,
    provenance_to_json,
    source_to_dict,
    validate_snapshot,
)
from tenno_ledger.timeutil import utc_now

BUNDLED_SNAPSHOT_PATH = "resources/catalog-v2.json"

# A candidate may only deactivate this many installed items without an
# explicit reviewed acknowledgement, expressed as a floor and a share of
# the installed active catalog. Both must be exceeded to block, so the
# small development catalog and normal refreshes are unaffected while a
# truncated or badly parsed full catalog cannot silently tombstone the
# installed one.
REDUCTION_MIN_ITEMS = 20
REDUCTION_MAX_FRACTION = 0.10


class CatalogError(Exception):
    """Catalog installation failed."""


class InvalidSnapshotError(CatalogError):
    """The snapshot candidate is malformed or breaks a validation rule."""


class CatalogConflictError(CatalogError):
    """The candidate would rekey an identity owned by another item."""


class CatalogReductionError(CatalogError):
    """The candidate would deactivate an unexplained share of the catalog."""


class BundledSnapshotMissing(CatalogError):
    """The bundled snapshot resource is absent or unreadable."""


@dataclass(frozen=True)
class CatalogDiff:
    """Record classification against the installed catalog.

    Conflicted or unclassified records make a candidate inapplicable;
    every other class is applied in one catalog transaction.
    """

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    reactivated: tuple[str, ...] = ()
    inactive: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    conflicted: tuple[str, ...] = ()
    unclassified: tuple[str, ...] = ()  # unused for snapshot installs


@dataclass(frozen=True)
class SourceDiff:
    """The same classification for the non-item sources of Mastery."""

    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    reactivated: tuple[str, ...] = ()
    inactive: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    conflicted: tuple[str, ...] = ()


@dataclass(frozen=True)
class InstallResult:
    sha256: str
    skipped: bool
    diff: CatalogDiff | None = None  # items
    source_diff: SourceDiff | None = None


def load_bundled_snapshot_text() -> str:
    """Read the bundled snapshot resource as UTF-8 text.

    A missing or unreadable resource is a catalog failure, not a crash:
    the generated snapshot is not stored in version control, so a fresh
    checkout can legitimately reach startup without it and must get the
    recoverable error path instead of a traceback.
    """
    resource = importlib.resources.files("tenno_ledger").joinpath(
        BUNDLED_SNAPSHOT_PATH
    )
    try:
        return resource.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BundledSnapshotMissing(
            f"the catalog file {BUNDLED_SNAPSHOT_PATH} is missing or "
            f"unreadable ({exc}). Build it with tools/fetch_sources.py and "
            "tools/build_catalog.py, as the README explains"
        ) from exc


def install_bundled_catalog(
    connection,
    *,
    snapshot_text: str | None = None,
) -> InstallResult:
    """Install a snapshot candidate, or skip when it is already recorded.

    Steps: compute the SHA-256 over the exact file bytes, skip when that
    snapshot is already recorded, parse and validate the complete
    candidate before touching any table, diff it against the installed
    catalog, then apply item, Mastery source, alias, and snapshot changes
    in one transaction. Personal-progress rows are never written here; any
    failure leaves the previously installed catalog intact.

    A candidate that would deactivate a large share of the installed items
    or of the installed sources is refused unless it carries a matching
    reviewed acknowledgement; installation never acknowledges a reduction
    on its own.
    """
    text = load_bundled_snapshot_text() if snapshot_text is None else snapshot_text
    sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if _snapshot_recorded(connection, sha256):
        return InstallResult(sha256=sha256, skipped=True)
    try:
        snapshot = deserialize_snapshot(text)
    except SnapshotParseError as exc:
        raise InvalidSnapshotError(str(exc)) from exc
    violations = validate_snapshot(snapshot)
    if violations:
        detail = "; ".join(
            f"{violation.rule.value}: {violation.message}"
            for violation in violations
        )
        raise InvalidSnapshotError(detail)
    if not snapshot.items:
        raise InvalidSnapshotError("snapshot contains no items")
    diff = diff_snapshot(connection, snapshot)
    source_diff = diff_sources(connection, snapshot)
    conflicts = diff.conflicted + source_diff.conflicted
    if conflicts:
        raise CatalogConflictError(
            "candidate would rekey existing identities: " + "; ".join(conflicts)
        )
    _check_reduction(connection, diff, snapshot.reduction_review)
    _check_source_reduction(connection, source_diff, snapshot.reduction_review)
    with transaction(connection):
        _write_catalog_rows(connection, snapshot, sha256, diff)
        _write_source_rows(connection, snapshot, sha256, source_diff)
        _record_snapshot(connection, snapshot, sha256)
    return InstallResult(
        sha256=sha256, skipped=False, diff=diff, source_diff=source_diff
    )


def _check_reduction(
    connection,
    diff: CatalogDiff,
    reviewed_reduction: ReductionReview | None,
) -> None:
    """Refuse an unexplained large reduction of the installed catalog."""
    installed_active = connection.execute(
        "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
    ).fetchone()["n"]
    _require_review(
        "items",
        removed=len(diff.inactive),
        installed_active=installed_active,
        reviewed=(
            None if reviewed_reduction is None else reviewed_reduction.removed_items
        ),
    )


def _check_source_reduction(
    connection,
    diff: SourceDiff,
    reviewed_reduction: ReductionReview | None,
) -> None:
    """The same guard for Mastery sources, counted on their own."""
    installed_active = connection.execute(
        "SELECT COUNT(*) AS n FROM mastery_sources WHERE is_active = 1"
    ).fetchone()["n"]
    _require_review(
        "Mastery sources",
        removed=len(diff.inactive),
        installed_active=installed_active,
        reviewed=(
            None
            if reviewed_reduction is None
            else reviewed_reduction.removed_sources
        ),
    )


def _require_review(
    label: str,
    *,
    removed: int,
    installed_active: int,
    reviewed: int | None,
) -> None:
    if removed < REDUCTION_MIN_ITEMS:
        return
    if removed <= installed_active * REDUCTION_MAX_FRACTION:
        return
    limit = installed_active * REDUCTION_MAX_FRACTION
    if reviewed is None:
        raise CatalogReductionError(
            f"the catalog candidate would deactivate {removed} of "
            f"{installed_active} installed {label}, above the reviewed limit "
            f"of {REDUCTION_MIN_ITEMS} {label} and "
            f"{REDUCTION_MAX_FRACTION:.1%} ({limit:.0f} {label}). "
            "An explicit reviewed acknowledgement is required before this "
            "candidate can be applied. The installed catalog and personal "
            "progress were not changed."
        )
    if reviewed != removed:
        raise CatalogReductionError(
            f"the reviewed acknowledgement expects "
            f"{reviewed} removed {label} but the "
            f"candidate removes {removed}; the review is stale or does not "
            "describe this candidate. The installed catalog and personal "
            "progress were not changed."
        )


def diff_snapshot(connection, snapshot: Snapshot) -> CatalogDiff:
    """Classify the candidate records against the installed catalog."""
    installed, external_map = _load_installed(connection)
    candidate_ids = {item.id for item in snapshot.items}
    added: list[str] = []
    changed: list[str] = []
    reactivated: list[str] = []
    unchanged: list[str] = []
    conflicted: list[str] = []
    for item in snapshot.items:
        for external_id in item.external_ids:
            owner = external_map.get(
                (external_id.source, external_id.external_id)
            )
            if owner is not None and owner != item.id:
                conflicted.append(
                    f"external id ({external_id.source}, {external_id.external_id}) "
                    f"of {item.id} is already owned by {owner}"
                )
        current = installed.get(item.id)
        if current is None:
            added.append(item.id)
        elif not current.is_active:
            reactivated.append(item.id)
        elif _item_fields(item) == current.fields:
            unchanged.append(item.id)
        else:
            changed.append(item.id)
    inactive = [
        item_id
        for item_id, current in installed.items()
        if current.is_active and item_id not in candidate_ids
    ]
    return CatalogDiff(
        added=tuple(sorted(added)),
        changed=tuple(sorted(changed)),
        reactivated=tuple(sorted(reactivated)),
        inactive=tuple(sorted(inactive)),
        unchanged=tuple(sorted(unchanged)),
        conflicted=tuple(sorted(conflicted)),
    )


def diff_sources(connection, snapshot: Snapshot) -> SourceDiff:
    """Classify the candidate Mastery sources against the installed ones."""
    installed, external_map = _load_installed_sources(connection)
    candidate_ids = {source.id for source in snapshot.mastery_sources}
    added: list[str] = []
    changed: list[str] = []
    reactivated: list[str] = []
    unchanged: list[str] = []
    conflicted: list[str] = []
    for source in snapshot.mastery_sources:
        for external_id in source.external_ids:
            owner = external_map.get(
                (external_id.source, external_id.external_id)
            )
            if owner is not None and owner != source.id:
                conflicted.append(
                    f"external id ({external_id.source}, {external_id.external_id}) "
                    f"of {source.id} is already owned by {owner}"
                )
        current = installed.get(source.id)
        if current is None:
            added.append(source.id)
        elif not current.is_active:
            reactivated.append(source.id)
        elif _source_fields(source) == current.fields:
            unchanged.append(source.id)
        else:
            changed.append(source.id)
    inactive = [
        source_id
        for source_id, current in installed.items()
        if current.is_active and source_id not in candidate_ids
    ]
    return SourceDiff(
        added=tuple(sorted(added)),
        changed=tuple(sorted(changed)),
        reactivated=tuple(sorted(reactivated)),
        inactive=tuple(sorted(inactive)),
        unchanged=tuple(sorted(unchanged)),
        conflicted=tuple(sorted(conflicted)),
    )


@dataclass(frozen=True)
class _InstalledSource:
    is_active: bool
    fields: dict


def _load_installed_sources(
    connection,
) -> tuple[dict[str, _InstalledSource], dict]:
    external_map: dict[tuple[str, str], str] = {}
    external_by_source: dict[str, list[tuple[str, str, str | None]]] = {}
    for row in connection.execute(
        "SELECT source_id, source, external_id, external_name "
        "FROM mastery_source_external_ids"
    ):
        external_map[(row["source"], row["external_id"])] = row["source_id"]
        external_by_source.setdefault(row["source_id"], []).append(
            (row["source"], row["external_id"], row["external_name"])
        )
    installed: dict[str, _InstalledSource] = {}
    for row in connection.execute("SELECT * FROM mastery_sources"):
        installed[row["id"]] = _InstalledSource(
            is_active=bool(row["is_active"]),
            fields={
                "kind": row["kind"],
                "name": row["name"],
                "group": row["group_name"],
                "max_level": row["max_level"],
                "points_per_level": row["points_per_level"],
                "provenance": json.loads(row["provenance_json"]),
                "external_ids": sorted(external_by_source.get(row["id"], ())),
            },
        )
    return installed, external_map


def _source_fields(source: MasterySource) -> dict:
    return {
        "kind": source.kind.value,
        "name": source.name,
        "group": source.group,
        "max_level": source.max_level,
        "points_per_level": source.points_per_level,
        "provenance": json.loads(provenance_to_json(source.provenance)),
        "external_ids": sorted(
            (external.source, external.external_id, external.external_name)
            for external in source.external_ids
        ),
    }


@dataclass(frozen=True)
class _InstalledItem:
    id: str
    is_active: bool
    fields: dict


def _load_installed(connection) -> tuple[dict[str, _InstalledItem], dict]:
    external_map: dict[tuple[str, str], str] = {}
    external_by_item: dict[str, list[tuple[str, str, str | None]]] = {}
    for row in connection.execute(
        "SELECT item_id, source, external_id, external_name "
        "FROM catalog_external_ids"
    ):
        external_map[(row["source"], row["external_id"])] = row["item_id"]
        external_by_item.setdefault(row["item_id"], []).append(
            (row["source"], row["external_id"], row["external_name"])
        )
    installed: dict[str, _InstalledItem] = {}
    for row in connection.execute("SELECT * FROM catalog_items"):
        fields = _row_item_fields(row)
        fields["external_ids"] = sorted(external_by_item.get(row["id"], ()))
        installed[row["id"]] = _InstalledItem(
            id=row["id"], is_active=bool(row["is_active"]), fields=fields
        )
    return installed, external_map


def _item_fields(item: CatalogItem) -> dict:
    policy = item.mastery_policy
    return {
        "name": item.name,
        "name_en": item.name_en,
        "description": item.description,
        "category": item.category,
        "subcategory": item.subcategory,
        "variant": item.variant,
        "mastery_requirement": item.mastery_requirement,
        "mastery_kind": policy.kind.value,
        "max_rank": policy.max_rank,
        "points_per_rank": policy.points_per_rank,
        "credit_gate": policy.credit_gate.value,
        "rank_unlock": policy.rank_unlock.value,
        "is_mastery_counted": item.is_mastery_counted,
        "is_modular": item.is_modular,
        "wiki_page": item.wiki_page,
        "icon_id": item.icon_id,
        "provenance": json.loads(provenance_to_json(item.provenance)),
        "external_ids": sorted(
            (external.source, external.external_id, external.external_name)
            for external in item.external_ids
        ),
    }


def _row_item_fields(row) -> dict:
    return {
        "name": row["name"],
        "name_en": row["name_en"],
        "description": row["description"],
        "category": row["category"],
        "subcategory": row["subcategory"],
        "variant": row["variant"],
        "mastery_requirement": row["mastery_requirement"],
        "mastery_kind": row["mastery_kind"],
        "max_rank": row["max_rank"],
        "points_per_rank": row["points_per_rank"],
        "credit_gate": row["credit_gate"],
        "rank_unlock": row["rank_unlock"],
        "is_mastery_counted": bool(row["is_mastery_counted"]),
        "is_modular": bool(row["is_modular"]),
        "wiki_page": row["wiki_page"],
        "icon_id": row["icon_id"],
        "provenance": json.loads(row["provenance_json"]),
    }


def _write_catalog_rows(
    connection,
    snapshot: Snapshot,
    sha256: str,
    diff: CatalogDiff,
) -> None:
    """Apply item rows, external ids, and tombstones in the open transaction.

    This function is the fault-injection seam for tests: an exception
    here rolls back the whole candidate.
    """
    touched = set(diff.added) | set(diff.changed) | set(diff.reactivated)
    now = utc_now()
    for item in snapshot.items:
        if item.id not in touched:
            continue
        policy = item.mastery_policy
        connection.execute(
            """
            INSERT INTO catalog_items (
                id, name, name_en, description, category, subcategory,
                variant, mastery_requirement, mastery_kind, max_rank,
                points_per_rank, credit_gate, rank_unlock,
                is_mastery_counted, is_modular, wiki_page, icon_id,
                provenance_json, is_active, first_seen_snapshot,
                last_seen_snapshot, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                name_en = excluded.name_en,
                description = excluded.description,
                category = excluded.category,
                subcategory = excluded.subcategory,
                variant = excluded.variant,
                mastery_requirement = excluded.mastery_requirement,
                mastery_kind = excluded.mastery_kind,
                max_rank = excluded.max_rank,
                points_per_rank = excluded.points_per_rank,
                credit_gate = excluded.credit_gate,
                rank_unlock = excluded.rank_unlock,
                is_mastery_counted = excluded.is_mastery_counted,
                is_modular = excluded.is_modular,
                wiki_page = excluded.wiki_page,
                icon_id = excluded.icon_id,
                provenance_json = excluded.provenance_json,
                is_active = 1,
                last_seen_snapshot = excluded.last_seen_snapshot,
                updated_at = excluded.updated_at
            """,
            (
                item.id,
                item.name,
                item.name_en,
                item.description,
                item.category,
                item.subcategory,
                item.variant,
                item.mastery_requirement,
                policy.kind.value,
                policy.max_rank,
                policy.points_per_rank,
                policy.credit_gate.value,
                policy.rank_unlock.value,
                int(item.is_mastery_counted),
                int(item.is_modular),
                item.wiki_page,
                item.icon_id,
                provenance_to_json(item.provenance),
                sha256,
                sha256,
                now,
            ),
        )
        connection.execute(
            "DELETE FROM catalog_external_ids WHERE item_id = ?", (item.id,)
        )
        for external_id in item.external_ids:
            connection.execute(
                """
                INSERT INTO catalog_external_ids (
                    item_id, source, external_id, external_name
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    item.id,
                    external_id.source,
                    external_id.external_id,
                    external_id.external_name,
                ),
            )
    for item_id in diff.inactive:
        connection.execute(
            "UPDATE catalog_items SET is_active = 0, updated_at = ? WHERE id = ?",
            (now, item_id),
        )


def _write_source_rows(
    connection,
    snapshot: Snapshot,
    sha256: str,
    diff: SourceDiff,
) -> None:
    """Apply source rows, external ids, and tombstones in the transaction.

    Like the item writer, this is a fault-injection seam for tests.
    """
    touched = set(diff.added) | set(diff.changed) | set(diff.reactivated)
    now = utc_now()
    for source in snapshot.mastery_sources:
        if source.id not in touched:
            connection.execute(
                "UPDATE mastery_sources SET last_seen_snapshot = ? WHERE id = ?",
                (sha256, source.id),
            )
            continue
        connection.execute(
            """
            INSERT INTO mastery_sources (
                id, kind, name, group_name, max_level, points_per_level,
                provenance_json, is_active, first_seen_snapshot,
                last_seen_snapshot, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                kind = excluded.kind,
                name = excluded.name,
                group_name = excluded.group_name,
                max_level = excluded.max_level,
                points_per_level = excluded.points_per_level,
                provenance_json = excluded.provenance_json,
                is_active = 1,
                last_seen_snapshot = excluded.last_seen_snapshot,
                updated_at = excluded.updated_at
            """,
            (
                source.id,
                source.kind.value,
                source.name,
                source.group,
                source.max_level,
                source.points_per_level,
                provenance_to_json(source.provenance),
                sha256,
                sha256,
                now,
            ),
        )
        connection.execute(
            "DELETE FROM mastery_source_external_ids WHERE source_id = ?",
            (source.id,),
        )
        for external_id in source.external_ids:
            connection.execute(
                """
                INSERT INTO mastery_source_external_ids (
                    source_id, source, external_id, external_name
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    source.id,
                    external_id.source,
                    external_id.external_id,
                    external_id.external_name,
                ),
            )
    for source_id in diff.inactive:
        connection.execute(
            "UPDATE mastery_sources SET is_active = 0, updated_at = ? "
            "WHERE id = ?",
            (now, source_id),
        )


def _record_snapshot(connection, snapshot: Snapshot, sha256: str) -> None:
    connection.execute(
        """
        INSERT INTO catalog_snapshots (
            sha256, schema_version, generated_at, applied_at,
            source_metadata_json
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            sha256,
            snapshot.schema_version,
            snapshot.generated_at,
            utc_now(),
            json.dumps(
                [source_to_dict(source) for source in snapshot.sources],
                sort_keys=True,
            ),
        ),
    )


def _snapshot_recorded(connection, sha256: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM catalog_snapshots WHERE sha256 = ?", (sha256,)
    ).fetchone()
    return row is not None
