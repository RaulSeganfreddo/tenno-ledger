import json
from pathlib import Path

import pytest

from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    RankUnlock,
    SourceReference,
)
from tenno_ledger.snapshot import (
    SCHEMA_VERSION,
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


def test_bundled_resource_parses_and_validates() -> None:
    import importlib.resources

    resource = importlib.resources.files("tenno_ledger").joinpath(
        "resources/catalog-v1.json"
    )
    snapshot = deserialize_snapshot(resource.read_text(encoding="utf-8"))
    assert len(snapshot.items) == 12
    assert validate_snapshot(snapshot) == ()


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
    payload["schema_version"] = 2
    snapshot = deserialize_snapshot(_text(payload))
    assert snapshot.schema_version == 2
    rules = {v.rule for v in validate_snapshot(snapshot)}
    assert SnapshotRule.SCHEMA_VERSION in rules
