from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import json

from tenno_ledger.models import CatalogItem, CreditGate, ExternalId, MasteryKind, RankUnlock

SCHEMA_VERSION = 1

ALLOWED_PROVENANCE_SOURCES = frozenset({"de", "wiki", "reviewed"})


class SnapshotRule(StrEnum):
    SCHEMA_VERSION = "schema_version"
    TIMESTAMP = "timestamp"
    EMPTY_SOURCE = "empty_source"
    DUPLICATE_ID = "duplicate_id"
    DUPLICATE_EXTERNAL_ID = "duplicate_external_id"
    ITEM_ORDER = "item_order"
    POLICY_VALUES = "policy_values"
    INVALID_VALUE = "invalid_value"
    PROVENANCE = "provenance"
    COUNTED_NONE = "counted_none"


@dataclass(frozen=True)
class SnapshotViolation:
    rule: SnapshotRule
    message: str


@dataclass(frozen=True)
class SourceMetadata:
    name: str
    url: str
    revision: str
    retrieved_at: str
    sha256: str


@dataclass(frozen=True)
class Snapshot:
    schema_version: int
    generated_at: str
    sources: tuple[SourceMetadata, ...]
    items: tuple[CatalogItem, ...]


def build_snapshot(
    items: Iterable[CatalogItem],
    sources: Iterable[SourceMetadata],
    generated_at: str | None = None,
) -> Snapshot:
    """Sort items by id and wrap them in a Snapshot."""
    if generated_at is None:
        generated_at = _utc_now()
    return Snapshot(
        schema_version=SCHEMA_VERSION,
        generated_at=generated_at,
        sources=tuple(sources),
        items=tuple(sorted(items, key=lambda item: item.id)),
    )


def item_to_dict(item: CatalogItem) -> dict:
    """Serialize a CatalogItem into the snapshot contract shape."""
    data: dict = {
        "id": item.id,
        "name": item.name,
        "category": item.category,
    }
    if item.name_en is not None:
        data["name_en"] = item.name_en
    if item.description is not None:
        data["description"] = item.description
    if item.subcategory is not None:
        data["subcategory"] = item.subcategory
    if item.variant is not None:
        data["variant"] = item.variant
    if item.mastery_requirement is not None:
        data["mastery_requirement"] = item.mastery_requirement
    data["is_mastery_counted"] = item.is_mastery_counted
    data["is_modular"] = item.is_modular
    if item.wiki_page is not None:
        data["wiki_page"] = item.wiki_page
    if item.icon_id is not None:
        data["icon_id"] = item.icon_id
    data["mastery_policy"] = {
        "kind": item.mastery_policy.kind.value,
        "max_rank": item.mastery_policy.max_rank,
        "points_per_rank": item.mastery_policy.points_per_rank,
        "credit_gate": item.mastery_policy.credit_gate.value,
        "rank_unlock": item.mastery_policy.rank_unlock.value,
    }
    data["external_ids"] = [
        _external_id_to_dict(external_id) for external_id in item.external_ids
    ]
    data["provenance"] = {
        field: {"source": reference.source, "external_id": reference.external_id}
        for field, reference in sorted(item.provenance.items())
    }
    return data


def serialize(snapshot: Snapshot) -> str:
    """Serialize the snapshot to UTF-8 JSON with a final newline."""
    payload = {
        "schema_version": snapshot.schema_version,
        "generated_at": snapshot.generated_at,
        "sources": [_source_to_dict(source) for source in snapshot.sources],
        "items": [item_to_dict(item) for item in snapshot.items],
    }
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def validate_snapshot(snapshot: Snapshot) -> tuple[SnapshotViolation, ...]:
    """Return one violation per broken contract rule; empty when valid."""
    violations: list[SnapshotViolation] = []
    if snapshot.schema_version != SCHEMA_VERSION:
        violations.append(
            SnapshotViolation(
                SnapshotRule.SCHEMA_VERSION,
                f"schema_version {snapshot.schema_version}, expected {SCHEMA_VERSION}",
            )
        )
    if not _is_utc_timestamp(snapshot.generated_at):
        violations.append(
            SnapshotViolation(
                SnapshotRule.TIMESTAMP,
                f"generated_at {snapshot.generated_at!r} is not a UTC timestamp",
            )
        )
    for source in snapshot.sources:
        if not source.name or not (source.url or source.revision or source.sha256):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.EMPTY_SOURCE,
                    f"source metadata incomplete: {source.name!r}",
                )
            )
        if source.retrieved_at and not _is_utc_timestamp(source.retrieved_at):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.TIMESTAMP,
                    f"source {source.name!r} retrieved_at is not a UTC timestamp",
                )
            )
    ids = [item.id for item in snapshot.items]
    if len(set(ids)) != len(ids):
        duplicates = sorted(
            item_id for item_id, count in Counter(ids).items() if count > 1
        )
        violations.append(
            SnapshotViolation(
                SnapshotRule.DUPLICATE_ID,
                f"duplicate canonical ids: {duplicates}",
            )
        )
    if ids != sorted(ids):
        violations.append(
            SnapshotViolation(
                SnapshotRule.ITEM_ORDER, "items are not sorted by canonical id"
            )
        )
    seen_external: set[tuple[str, str]] = set()
    for item in snapshot.items:
        for external_id in item.external_ids:
            pair = (external_id.source, external_id.external_id)
            if pair in seen_external:
                violations.append(
                    SnapshotViolation(
                        SnapshotRule.DUPLICATE_EXTERNAL_ID,
                        f"duplicate external id {pair} on {item.id}",
                    )
                )
            seen_external.add(pair)
        policy = item.mastery_policy
        if (
            policy.kind not in MasteryKind
            or policy.credit_gate not in CreditGate
            or policy.rank_unlock not in RankUnlock
        ):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.POLICY_VALUES,
                    f"unknown policy value on {item.id}",
                )
            )
        if (
            item.mastery_requirement is not None
            and item.mastery_requirement < 0
        ):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.INVALID_VALUE,
                    f"negative mastery_requirement on {item.id}",
                )
            )
        for field, reference in item.provenance.items():
            if (
                reference.source not in ALLOWED_PROVENANCE_SOURCES
                or not reference.external_id
            ):
                violations.append(
                    SnapshotViolation(
                        SnapshotRule.PROVENANCE,
                        f"invalid provenance for {item.id}.{field}",
                    )
                )
        if item.is_mastery_counted and policy.kind is MasteryKind.NONE:
            violations.append(
                SnapshotViolation(
                    SnapshotRule.COUNTED_NONE,
                    f"counted item {item.id} has kind none",
                )
            )
    return tuple(violations)


def _external_id_to_dict(external_id: ExternalId) -> dict:
    data = {"source": external_id.source, "external_id": external_id.external_id}
    if external_id.external_name is not None:
        data["external_name"] = external_id.external_name
    return data


def _source_to_dict(source: SourceMetadata) -> dict:
    return {
        "name": source.name,
        "url": source.url,
        "revision": source.revision,
        "retrieved_at": source.retrieved_at,
        "sha256": source.sha256,
    }


_RFC3339_FORMATS = (
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%fZ",
)


def _is_utc_timestamp(value: str) -> bool:
    if not value:
        return False
    for fmt in _RFC3339_FORMATS:
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        return True
    return False


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
