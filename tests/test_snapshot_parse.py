import json
from dataclasses import replace
from pathlib import Path

import pytest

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
from tenno_ledger.services.catalog import BUNDLED_SNAPSHOT_PATH
from tenno_ledger.snapshot import (
    SCHEMA_VERSION,
    ReductionReview,
    Snapshot,
    SnapshotParseError,
    SnapshotRule,
    SourceMetadata,
    build_snapshot,
    deserialize_snapshot,
    serialize,
    validate_snapshot,
)
from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import match_records, normalize_item

from catalog_helpers import needs_built_catalog

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "raw"


def sample_item() -> CatalogItem:
    return CatalogItem(
        id="de:/Lotus/Items/Sample",
        name="Sample",
        category="weapon",
        subcategory="melee",
        mastery_requirement=0,
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(
            ExternalId("de", "/Lotus/Items/Sample", "Sample"),
            ExternalId("wiki", "Sample", "Sample"),
        ),
        provenance={
            "name": SourceReference("de", "/Lotus/Items/Sample"),
            "mastery_policy": SourceReference("wiki", "Sample"),
        },
    )


def sample_source() -> SourceMetadata:
    return SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc123",
    )


def sample() -> Snapshot:
    return build_snapshot(
        [sample_item()],
        [sample_source()],
        generated_at="2026-08-26T12:00:00Z",
    )


def sample_text() -> str:
    return serialize(sample())


def test_round_trip_preserves_domain_values() -> None:
    snapshot = deserialize_snapshot(sample_text())
    assert snapshot == sample()
    assert validate_snapshot(snapshot) == ()


def test_round_trip_serialization_is_stable() -> None:
    text = serialize(deserialize_snapshot(sample_text()))
    assert text == sample_text()


def test_fixture_pipeline_snapshot_deserializes() -> None:
    de_records, wiki_records = load_records(FIXTURES)
    match = match_records(de_records, wiki_records)
    items = [normalize_item(de, wiki) for de, wiki in match.items]
    sources = load_source_metadata(FIXTURES)
    snapshot = build_snapshot(items, sources, generated_at="2026-08-26T12:00:00Z")
    parsed = deserialize_snapshot(serialize(snapshot))
    assert parsed == snapshot
    assert validate_snapshot(parsed) == ()


@needs_built_catalog
def test_bundled_resource_parses_and_validates() -> None:
    """The built catalog must be the full one, not the demo fixtures."""
    import importlib.resources

    resource = importlib.resources.files("tenno_ledger").joinpath(
        BUNDLED_SNAPSHOT_PATH
    )
    snapshot = deserialize_snapshot(resource.read_text(encoding="utf-8"))
    assert validate_snapshot(snapshot) == ()
    # Guards against building the application's catalog from the small
    # checked-in fixtures: the real catalog covers the whole game.
    assert len(snapshot.items) >= 500
    categories = {item.category for item in snapshot.items}
    assert {
        "warframe",
        "weapon",
        "companion",
        "companion_weapon",
        "archwing",
        "archwing_weapon",
        "necramech",
        "modular",
    } <= categories
    subcategories = {item.subcategory for item in snapshot.items}
    assert {"zaw", "kitgun", "amp", "k_drive"} <= subcategories
    # The fixtures build has only the reviewed Intrinsics.
    assert {source.kind for source in snapshot.mastery_sources} == set(
        MasterySourceKind
    )


def test_invalid_json_rejected() -> None:
    with pytest.raises(SnapshotParseError, match="not valid JSON"):
        deserialize_snapshot("{not json")


def _payload() -> dict:
    return json.loads(sample_text())


def _text(payload: dict) -> str:
    return json.dumps(payload)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.pop("schema_version"), "schema_version"),
        (lambda p: p.__setitem__("schema_version", True), "schema_version"),
        (lambda p: p.__setitem__("schema_version", "1"), "schema_version"),
        (lambda p: p.pop("generated_at"), "generated_at"),
        (lambda p: p.__setitem__("generated_at", "2026-08-26 12:00:00"), "generated_at"),
        (lambda p: p.__setitem__("items", {}), "items"),
        (
            lambda p: p["items"][0].__setitem__("is_mastery_counted", "true"),
            "is_mastery_counted",
        ),
        (lambda p: p["items"][0].pop("external_ids"), "external_ids"),
        (
            lambda p: p["items"][0]["external_ids"][0].pop("external_id"),
            "external_ids",
        ),
        (
            lambda p: p["items"][0].__setitem__(
                "mastery_policy",
                {"kind": "mystery", "max_rank": 30, "points_per_rank": 100,
                 "credit_gate": "none", "rank_unlock": "fixed"},
            ),
            "mastery_policy",
        ),
        (
            lambda p: p["items"][0]["mastery_policy"].__setitem__("max_rank", -1),
            "max_rank",
        ),
        (
            lambda p: p["items"][0]["mastery_policy"].__setitem__("max_rank", 2.5),
            "max_rank",
        ),
        (lambda p: p["items"][0].__setitem__("mastery_requirement", -3), "mastery_requirement"),
        (lambda p: p["items"][0].__setitem__("provenance", []), "provenance"),
        (
            lambda p: p["items"][0]["provenance"]["name"].__setitem__("source", ""),
            "provenance",
        ),
        (lambda p: p.pop("sources"), "sources"),
        (lambda p: p.__setitem__("sources", "not-a-list"), "sources"),
        (lambda p: p.__setitem__("items", [42]), "items"),
    ],
)
def test_malformed_snapshots_rejected(mutate, message: str) -> None:
    payload = _payload()
    mutate(payload)
    with pytest.raises(SnapshotParseError, match=message):
        deserialize_snapshot(_text(payload))


def test_root_must_be_object() -> None:
    with pytest.raises(SnapshotParseError):
        deserialize_snapshot("[1, 2, 3]")


def test_wrong_schema_version_parses_but_fails_validation() -> None:
    payload = _payload()
    payload["schema_version"] = SCHEMA_VERSION + 1
    snapshot = deserialize_snapshot(_text(payload))
    assert snapshot.schema_version == SCHEMA_VERSION + 1
    rules = {v.rule for v in validate_snapshot(snapshot)}
    assert SnapshotRule.SCHEMA_VERSION in rules


def test_reduction_review_round_trip() -> None:
    snapshot = build_snapshot(
        [sample_item()],
        [sample_source()],
        generated_at="2026-08-26T12:00:00Z",
        reduction_review=ReductionReview(reason="Reviewed removal", removed_items=42),
    )
    parsed = deserialize_snapshot(serialize(snapshot))
    assert parsed == snapshot
    assert parsed.reduction_review == ReductionReview(
        reason="Reviewed removal", removed_items=42
    )
    assert validate_snapshot(parsed) == ()


def test_absent_reduction_review_stays_none() -> None:
    assert deserialize_snapshot(sample_text()).reduction_review is None
    assert "reduction_review" not in json.loads(sample_text())


@pytest.mark.parametrize(
    ("review", "message"),
    [
        ("not-an-object", "reduction_review"),
        ({"removed_items": 1}, "reason"),
        ({"reason": "   ", "removed_items": 1}, "reason"),
        ({"reason": "Reviewed"}, "removed_items"),
        ({"reason": "Reviewed", "removed_items": -1}, "removed_items"),
    ],
)
def test_malformed_reduction_review_rejected(review, message: str) -> None:
    payload = _payload()
    payload["reduction_review"] = review
    with pytest.raises(SnapshotParseError, match=message):
        deserialize_snapshot(_text(payload))


def test_empty_reason_in_constructed_snapshot_fails_validation() -> None:
    snapshot = build_snapshot(
        [sample_item()],
        [sample_source()],
        generated_at="2026-08-26T12:00:00Z",
        reduction_review=ReductionReview(reason="  ", removed_items=1),
    )
    rules = {v.rule for v in validate_snapshot(snapshot)}
    assert SnapshotRule.REDUCTION_REVIEW in rules


def sample_mastery_source(
    identifier: str, *, external: str | None = None
) -> MasterySource:
    reference = SourceReference("wiki", identifier)
    return MasterySource(
        id=f"de:{identifier}",
        kind=MasterySourceKind.NODE,
        name=identifier,
        group="Earth",
        max_level=1,
        points_per_level=24,
        external_ids=(ExternalId("de", external or identifier),),
        provenance={"name": reference},
    )


def _with_sources() -> Snapshot:
    return build_snapshot(
        [sample_item()],
        [sample_source()],
        generated_at="2026-08-26T12:00:00Z",
        mastery_sources=[
            sample_mastery_source("SolNode2"),
            sample_mastery_source("SolNode1"),
        ],
    )


def test_mastery_sources_round_trip_sorted_by_id() -> None:
    snapshot = _with_sources()
    assert [s.id for s in snapshot.mastery_sources] == ["de:SolNode1", "de:SolNode2"]
    parsed = deserialize_snapshot(serialize(snapshot))
    assert parsed == snapshot
    assert validate_snapshot(parsed) == ()
    assert serialize(parsed) == serialize(snapshot)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.pop("mastery_sources"), "mastery_sources"),
        (lambda p: p.__setitem__("mastery_sources", [1]), "must be an object"),
        (lambda p: p["mastery_sources"][0].__setitem__("kind", "relay"), "enum"),
        (lambda p: p["mastery_sources"][0].pop("group"), "group"),
        (lambda p: p["mastery_sources"][0].__setitem__("name", ""), "name"),
        (lambda p: p["mastery_sources"][0].__setitem__("max_level", 0), "max_level"),
        (lambda p: p["mastery_sources"][0].__setitem__("max_level", 2), "max_level"),
        (
            lambda p: p["mastery_sources"][0].__setitem__("points_per_level", -1),
            "points_per_level",
        ),
        (
            lambda p: p["mastery_sources"][0].__setitem__("points_per_level", True),
            "points_per_level",
        ),
        (lambda p: p["mastery_sources"][0].pop("external_ids"), "external_ids"),
        (lambda p: p["mastery_sources"][0].pop("provenance"), "provenance"),
    ],
)
def test_malformed_mastery_source_is_refused(mutate, message: str) -> None:
    payload = json.loads(serialize(_with_sources()))
    mutate(payload)
    with pytest.raises(SnapshotParseError, match=message):
        deserialize_snapshot(json.dumps(payload))


@pytest.mark.parametrize(
    ("sources", "rule"),
    [
        (
            (sample_mastery_source("A"), sample_mastery_source("A", external="B")),
            SnapshotRule.DUPLICATE_ID,
        ),
        (
            (sample_mastery_source("A"), sample_mastery_source("B", external="A")),
            SnapshotRule.DUPLICATE_EXTERNAL_ID,
        ),
        (
            (sample_mastery_source("B"), sample_mastery_source("A")),
            SnapshotRule.SOURCE_ORDER,
        ),
        (
            (
                replace(
                    sample_mastery_source("A"),
                    provenance={"name": SourceReference("html", "A")},
                ),
            ),
            SnapshotRule.PROVENANCE,
        ),
    ],
)
def test_invalid_mastery_sources_fail_validation(sources, rule) -> None:
    snapshot = replace(_with_sources(), mastery_sources=sources)
    assert rule in {v.rule for v in validate_snapshot(snapshot)}


def test_version_1_snapshot_is_reported_as_unsupported_version() -> None:
    payload = _payload()
    payload["schema_version"] = 1
    del payload["mastery_sources"]
    snapshot = deserialize_snapshot(_text(payload))
    assert [v.rule for v in validate_snapshot(snapshot)] == [
        SnapshotRule.SCHEMA_VERSION
    ]


@pytest.mark.parametrize(
    ("mutate", "field"),
    [
        (
            lambda p: p["items"][0].__setitem__("mastery_requirement", 10**6 + 1),
            "mastery_requirement",
        ),
        (
            lambda p: p["items"][0]["mastery_policy"].__setitem__(
                "max_rank", 2**63
            ),
            "max_rank",
        ),
        (
            lambda p: p["items"][0]["mastery_policy"].__setitem__(
                "points_per_rank", 10**6 + 1
            ),
            "points_per_rank",
        ),
        (
            lambda p: p["mastery_sources"][0].__setitem__(
                "points_per_level", 2**63
            ),
            "points_per_level",
        ),
        (
            lambda p: p.__setitem__(
                "reduction_review",
                {"reason": "r", "removed_items": 10**6 + 1},
            ),
            "removed_items",
        ),
        (
            lambda p: p.__setitem__(
                "reduction_review",
                {"reason": "r", "removed_items": 0, "removed_sources": 10**6 + 1},
            ),
            "removed_sources",
        ),
    ],
)
def test_oversized_integers_fail_validation(mutate, field: str) -> None:
    payload = json.loads(serialize(_with_sources()))
    mutate(payload)
    violations = validate_snapshot(deserialize_snapshot(json.dumps(payload)))
    assert [v.rule for v in violations] == [SnapshotRule.INVALID_VALUE]
    assert field in violations[0].message


def test_largest_accepted_integer_is_valid() -> None:
    payload = json.loads(serialize(_with_sources()))
    payload["mastery_sources"][0]["points_per_level"] = 10**6
    assert validate_snapshot(deserialize_snapshot(json.dumps(payload))) == ()


@pytest.mark.parametrize("text", ["[" * 200_000, "9" * 5_000])
def test_extreme_snapshot_json_is_a_parse_error(text: str) -> None:
    with pytest.raises(SnapshotParseError, match="not valid JSON"):
        deserialize_snapshot(text)


def test_removed_sources_round_trip_and_stay_optional() -> None:
    review = ReductionReview("Reviewed", removed_items=0, removed_sources=21)
    snapshot = replace(_with_sources(), reduction_review=review)
    text = serialize(snapshot)
    assert deserialize_snapshot(text).reduction_review == review
    without = replace(review, removed_sources=None)
    text = serialize(replace(snapshot, reduction_review=without))
    assert "removed_sources" not in text
    assert deserialize_snapshot(text).reduction_review == without


@pytest.mark.parametrize("value", [-1, "1", True])
def test_malformed_removed_sources_rejected(value) -> None:
    payload = json.loads(serialize(_with_sources()))
    payload["reduction_review"] = {
        "reason": "r",
        "removed_items": 0,
        "removed_sources": value,
    }
    with pytest.raises(SnapshotParseError, match="removed_sources"):
        deserialize_snapshot(json.dumps(payload))


def test_negative_removed_sources_fails_validation() -> None:
    snapshot = replace(
        _with_sources(),
        reduction_review=ReductionReview("r", 0, removed_sources=-1),
    )
    rules = {v.rule for v in validate_snapshot(snapshot)}
    assert SnapshotRule.REDUCTION_REVIEW in rules
