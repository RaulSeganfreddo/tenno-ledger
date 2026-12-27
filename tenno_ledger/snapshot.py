from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
import json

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
from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    MasterySource,
    MasterySourceKind,
    RankUnlock,
    SourceReference,
)
from tenno_ledger.timeutil import is_utc_timestamp, utc_now

SCHEMA_VERSION = 2

ALLOWED_PROVENANCE_SOURCES = frozenset({"de", "wiki", "reviewed"})
# Far above any real rank, level, or point value. A larger integer means a
# damaged candidate and could exceed what SQLite holds.
MAX_SNAPSHOT_INTEGER = 1_000_000


class SnapshotRule(StrEnum):
    SCHEMA_VERSION = "schema_version"
    TIMESTAMP = "timestamp"
    EMPTY_SOURCE = "empty_source"
    DUPLICATE_ID = "duplicate_id"
    DUPLICATE_EXTERNAL_ID = "duplicate_external_id"
    ITEM_ORDER = "item_order"
    SOURCE_ORDER = "source_order"
    POLICY_VALUES = "policy_values"
    INVALID_VALUE = "invalid_value"
    PROVENANCE = "provenance"
    COUNTED_NONE = "counted_none"
    REDUCTION_REVIEW = "reduction_review"


@dataclass(frozen=True)
class SnapshotViolation:
    rule: SnapshotRule
    message: str


@dataclass(frozen=True)
class ReductionReview:
    """Explicit reviewed acknowledgement of a large catalog reduction.

    The install service refuses a candidate that would deactivate an
    unexplained share of the installed catalog. A reviewer who confirmed
    the reduction provides this acknowledgement with the exact number of
    items the candidate is expected to remove, so a stale review can
    never blanket-approve a different loss. Mastery sources are guarded
    separately and acknowledged by removed_sources in the same way.
    """

    reason: str
    removed_items: int
    removed_sources: int | None = None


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
    reduction_review: ReductionReview | None = None
    # Non-item sources of Mastery; "sources" above is where the data came from.
    mastery_sources: tuple[MasterySource, ...] = ()


def build_snapshot(
    items: Iterable[CatalogItem],
    sources: Iterable[SourceMetadata],
    generated_at: str | None = None,
    reduction_review: ReductionReview | None = None,
    mastery_sources: Iterable[MasterySource] = (),
) -> Snapshot:
    """Sort items and mastery sources by id and wrap them in a Snapshot."""
    if generated_at is None:
        generated_at = utc_now()
    return Snapshot(
        schema_version=SCHEMA_VERSION,
        generated_at=generated_at,
        sources=tuple(sources),
        items=tuple(sorted(items, key=lambda item: item.id)),
        reduction_review=reduction_review,
        mastery_sources=tuple(
            sorted(mastery_sources, key=lambda source: source.id)
        ),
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
    data["provenance"] = _provenance_to_dict(item.provenance)
    return data


def mastery_source_to_dict(source: MasterySource) -> dict:
    """Serialize a MasterySource into the snapshot contract shape."""
    return {
        "id": source.id,
        "kind": source.kind.value,
        "name": source.name,
        "group": source.group,
        "max_level": source.max_level,
        "points_per_level": source.points_per_level,
        "external_ids": [
            _external_id_to_dict(external_id) for external_id in source.external_ids
        ],
        "provenance": _provenance_to_dict(source.provenance),
    }


def _provenance_to_dict(provenance: Mapping[str, SourceReference]) -> dict:
    return {
        field: {"source": reference.source, "external_id": reference.external_id}
        for field, reference in sorted(provenance.items())
    }


def serialize(snapshot: Snapshot) -> str:
    """Serialize the snapshot to UTF-8 JSON with a final newline."""
    payload = {
        "schema_version": snapshot.schema_version,
        "generated_at": snapshot.generated_at,
        "sources": [_source_to_dict(source) for source in snapshot.sources],
        "items": [item_to_dict(item) for item in snapshot.items],
        "mastery_sources": [
            mastery_source_to_dict(source) for source in snapshot.mastery_sources
        ],
    }
    review = snapshot.reduction_review
    if review is not None:
        payload["reduction_review"] = {
            "reason": review.reason,
            "removed_items": review.removed_items,
        }
        if review.removed_sources is not None:
            payload["reduction_review"]["removed_sources"] = review.removed_sources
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
    if not is_utc_timestamp(snapshot.generated_at):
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
        if source.retrieved_at and not is_utc_timestamp(source.retrieved_at):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.TIMESTAMP,
                    f"source {source.name!r} retrieved_at is not a UTC timestamp",
                )
            )
    review = snapshot.reduction_review
    if review is not None:
        if (
            not review.reason.strip()
            or review.removed_items < 0
            or (review.removed_sources is not None and review.removed_sources < 0)
        ):
            violations.append(
                SnapshotViolation(
                    SnapshotRule.REDUCTION_REVIEW,
                    "reduction review needs a non-empty reason and "
                    "non-negative removed_items and removed_sources counts",
                )
            )
        violations.extend(
            _oversized(
                "reduction_review",
                removed_items=review.removed_items,
                removed_sources=review.removed_sources,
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
        violations.extend(
            _oversized(
                item.id,
                mastery_requirement=item.mastery_requirement,
                max_rank=policy.max_rank,
                points_per_rank=policy.points_per_rank,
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
    violations.extend(_validate_mastery_sources(snapshot.mastery_sources))
    return tuple(violations)


def _validate_mastery_sources(
    mastery_sources: tuple[MasterySource, ...],
) -> list[SnapshotViolation]:
    violations: list[SnapshotViolation] = []
    ids = [source.id for source in mastery_sources]
    duplicates = sorted(
        source_id for source_id, count in Counter(ids).items() if count > 1
    )
    if duplicates:
        violations.append(
            SnapshotViolation(
                SnapshotRule.DUPLICATE_ID,
                f"duplicate mastery source ids: {duplicates}",
            )
        )
    if ids != sorted(ids):
        violations.append(
            SnapshotViolation(
                SnapshotRule.SOURCE_ORDER, "mastery sources are not sorted by id"
            )
        )
    seen_external: set[tuple[str, str]] = set()
    for source in mastery_sources:
        violations.extend(
            _oversized(
                source.id,
                max_level=source.max_level,
                points_per_level=source.points_per_level,
            )
        )
        for external_id in source.external_ids:
            pair = (external_id.source, external_id.external_id)
            if pair in seen_external:
                violations.append(
                    SnapshotViolation(
                        SnapshotRule.DUPLICATE_EXTERNAL_ID,
                        f"duplicate external id {pair} on {source.id}",
                    )
                )
            seen_external.add(pair)
        for field, reference in source.provenance.items():
            if (
                reference.source not in ALLOWED_PROVENANCE_SOURCES
                or not reference.external_id
            ):
                violations.append(
                    SnapshotViolation(
                        SnapshotRule.PROVENANCE,
                        f"invalid provenance for {source.id}.{field}",
                    )
                )
    return violations


def _oversized(owner: str, **values: int | None) -> list[SnapshotViolation]:
    # The value itself is left out: it can be thousands of digits long.
    return [
        SnapshotViolation(
            SnapshotRule.INVALID_VALUE,
            f"{field} on {owner} is above {MAX_SNAPSHOT_INTEGER}",
        )
        for field, value in values.items()
        if value is not None and value > MAX_SNAPSHOT_INTEGER
    ]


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


def source_to_dict(source: SourceMetadata) -> dict:
    """Serialize a SourceMetadata into the snapshot contract shape."""
    return _source_to_dict(source)


def provenance_to_json(provenance: Mapping[str, SourceReference]) -> str:
    """Serialize a provenance map into stable JSON for database storage."""
    return json.dumps(
        _provenance_to_dict(provenance),
        sort_keys=True,
        ensure_ascii=False,
    )


class SnapshotParseError(ValueError):
    """Snapshot JSON is malformed or contains invalid typed values.

    The snapshot is untrusted input: every field is type-checked before
    it is accepted. Semantic contract violations are reported separately
    by validate_snapshot().
    """


def deserialize_snapshot(text: str) -> Snapshot:
    """Parse snapshot JSON text into a Snapshot of domain objects."""
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError) as exc:
        # Also numbers with thousands of digits and extreme nesting.
        raise SnapshotParseError(f"snapshot is not valid JSON: {exc}") from exc
    try:
        if not isinstance(payload, dict):
            raise JsonShapeError("snapshot root must be an object")
        schema_version = require_int(payload, "schema_version", "snapshot")
        generated_at = require_str(payload, "generated_at", "snapshot")
        if not is_utc_timestamp(generated_at):
            raise JsonShapeError(
                f"snapshot.generated_at {generated_at!r} is not a UTC timestamp"
            )
        sources = _parse_sources(payload, "snapshot")
        items = _parse_items(payload, "snapshot")
        # Another version has no readable mastery sources: leave them out so
        # that validate_snapshot() reports the version, not a missing field.
        mastery_sources = (
            _parse_mastery_sources(payload, "snapshot")
            if schema_version == SCHEMA_VERSION
            else ()
        )
        reduction_review = _parse_reduction_review(payload, "snapshot")
    except JsonShapeError as exc:
        raise SnapshotParseError(str(exc)) from exc
    return Snapshot(
        schema_version=schema_version,
        generated_at=generated_at,
        sources=sources,
        items=items,
        reduction_review=reduction_review,
        mastery_sources=mastery_sources,
    )


def _parse_reduction_review(payload: dict, ctx: str) -> ReductionReview | None:
    raw = payload.get("reduction_review")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise JsonShapeError(f"{ctx}.reduction_review must be an object")
    review_ctx = f"{ctx}.reduction_review"
    reason = require_str(raw, "reason", review_ctx).strip()
    if not reason:
        raise JsonShapeError(f"{review_ctx}.reason must not be empty")
    return ReductionReview(
        reason=reason,
        removed_items=require_int(raw, "removed_items", review_ctx, minimum=0),
        removed_sources=optional_int(
            raw, "removed_sources", review_ctx, minimum=0
        ),
    )


def _parse_sources(payload: dict, ctx: str) -> tuple[SourceMetadata, ...]:
    raw_sources = require_list(payload, "sources", ctx)
    sources: list[SourceMetadata] = []
    for index, raw in enumerate(raw_sources):
        if not isinstance(raw, dict):
            raise JsonShapeError(f"{ctx}.sources[{index}] must be an object")
        source_ctx = f"{ctx}.sources[{index}]"
        sources.append(
            SourceMetadata(
                name=require_str(raw, "name", source_ctx),
                url=optional_str(raw, "url", source_ctx) or "",
                revision=optional_str(raw, "revision", source_ctx) or "",
                retrieved_at=optional_str(raw, "retrieved_at", source_ctx) or "",
                sha256=optional_str(raw, "sha256", source_ctx) or "",
            )
        )
    return tuple(sources)


def _parse_items(payload: dict, ctx: str) -> tuple[CatalogItem, ...]:
    raw_items = require_list(payload, "items", ctx)
    items: list[CatalogItem] = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise JsonShapeError(f"{ctx}.items[{index}] must be an object")
        items.append(_parse_item(raw, f"{ctx}.items[{index}]"))
    return tuple(items)


def _parse_item(raw: dict, ctx: str) -> CatalogItem:
    policy = _parse_policy(raw.get("mastery_policy"), ctx)
    external_ids = _parse_external_ids(raw, ctx)
    provenance = _parse_provenance(raw, ctx)
    item_id = require_str(raw, "id", ctx)
    name = require_str(raw, "name", ctx)
    category = require_str(raw, "category", ctx)
    return CatalogItem(
        id=item_id,
        name=name,
        category=category,
        mastery_policy=policy,
        is_mastery_counted=require_bool(raw, "is_mastery_counted", ctx),
        is_modular=require_bool(raw, "is_modular", ctx),
        external_ids=external_ids,
        provenance=provenance,
        name_en=optional_str(raw, "name_en", ctx),
        description=optional_str(raw, "description", ctx),
        subcategory=optional_str(raw, "subcategory", ctx),
        variant=optional_str(raw, "variant", ctx),
        mastery_requirement=optional_int(
            raw, "mastery_requirement", ctx, minimum=0
        ),
        wiki_page=optional_str(raw, "wiki_page", ctx),
        icon_id=optional_str(raw, "icon_id", ctx),
    )


def _parse_mastery_sources(payload: dict, ctx: str) -> tuple[MasterySource, ...]:
    raw_sources = require_list(payload, "mastery_sources", ctx)
    sources: list[MasterySource] = []
    for index, raw in enumerate(raw_sources):
        source_ctx = f"{ctx}.mastery_sources[{index}]"
        if not isinstance(raw, dict):
            raise JsonShapeError(f"{source_ctx} must be an object")
        sources.append(_parse_mastery_source(raw, source_ctx))
    return tuple(sources)


def _parse_mastery_source(raw: dict, ctx: str) -> MasterySource:
    kind_value = require_str(raw, "kind", ctx)
    try:
        kind = MasterySourceKind(kind_value)
    except ValueError as exc:
        raise JsonShapeError(f"{ctx} has an unknown enum value: {exc}") from exc
    source_id = require_str(raw, "id", ctx)
    name = require_str(raw, "name", ctx)
    group = require_str(raw, "group", ctx)
    max_level = require_int(raw, "max_level", ctx, minimum=1)
    points_per_level = require_int(raw, "points_per_level", ctx, minimum=0)
    external_ids = _parse_external_ids(raw, ctx)
    provenance = _parse_provenance(raw, ctx)
    try:
        return MasterySource(
            id=source_id,
            kind=kind,
            name=name,
            group=group,
            max_level=max_level,
            points_per_level=points_per_level,
            external_ids=external_ids,
            provenance=provenance,
        )
    except ValueError as exc:
        raise JsonShapeError(f"{ctx} is invalid: {exc}") from exc


def _parse_policy(raw, ctx: str) -> MasteryPolicy:
    if not isinstance(raw, dict):
        raise JsonShapeError(f"{ctx}.mastery_policy must be an object")
    policy_ctx = f"{ctx}.mastery_policy"
    try:
        kind = MasteryKind(require_str(raw, "kind", policy_ctx))
        credit_gate = CreditGate(require_str(raw, "credit_gate", policy_ctx))
        rank_unlock = RankUnlock(require_str(raw, "rank_unlock", policy_ctx))
    except ValueError as exc:
        raise JsonShapeError(f"{policy_ctx} has an unknown enum value: {exc}") from exc
    max_rank = require_int(raw, "max_rank", policy_ctx, minimum=0)
    points_per_rank = require_int(raw, "points_per_rank", policy_ctx, minimum=0)
    try:
        return MasteryPolicy(
            kind=kind,
            max_rank=max_rank,
            points_per_rank=points_per_rank,
            credit_gate=credit_gate,
            rank_unlock=rank_unlock,
        )
    except ValueError as exc:
        raise JsonShapeError(f"{policy_ctx} is invalid: {exc}") from exc


def _parse_external_ids(raw: dict, ctx: str) -> tuple[ExternalId, ...]:
    raw_external_ids = require_list(raw, "external_ids", ctx)
    external_ids: list[ExternalId] = []
    for index, value in enumerate(raw_external_ids):
        if not isinstance(value, dict):
            raise JsonShapeError(f"{ctx}.external_ids[{index}] must be an object")
        external_ctx = f"{ctx}.external_ids[{index}]"
        external_ids.append(
            ExternalId(
                source=require_str(value, "source", external_ctx),
                external_id=require_str(value, "external_id", external_ctx),
                external_name=optional_str(value, "external_name", external_ctx),
            )
        )
    return tuple(external_ids)


def _parse_provenance(raw: dict, ctx: str) -> dict[str, SourceReference]:
    raw_provenance = require_object(raw, "provenance", ctx)
    provenance: dict[str, SourceReference] = {}
    for field, value in raw_provenance.items():
        field_ctx = f"{ctx}.provenance.{field}"
        if not isinstance(value, dict):
            raise JsonShapeError(f"{field_ctx} must be an object")
        provenance[field] = SourceReference(
            source=require_str(value, "source", field_ctx),
            external_id=require_str(value, "external_id", field_ctx),
        )
    return provenance
