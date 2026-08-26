import json
from pathlib import Path

import pytest

from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import match_records, normalize_item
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
    SnapshotRule,
    SnapshotViolation,
    SourceMetadata,
    build_snapshot,
    item_to_dict,
    serialize,
    validate_snapshot,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "raw"

SKANA = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"


def skana_item() -> CatalogItem:
    return CatalogItem(
        id=f"de:{SKANA}",
        name="Skana",
        category="weapon",
        subcategory="melee",
        mastery_requirement=0,
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(
            ExternalId("de", SKANA, "Skana"),
            ExternalId("wiki", "Skana", "Skana"),
        ),
        provenance={
            "name": SourceReference("de", SKANA),
            "mastery_policy": SourceReference("wiki", "Skana"),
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


def sample_snapshot(
    items: list[CatalogItem] | None = None,
    sources: list[SourceMetadata] | None = None,
    generated_at: str = "2026-08-26T12:00:00Z",
) -> Snapshot:
    return build_snapshot(
        items or [skana_item()],
        sources or [sample_source()],
        generated_at=generated_at,
    )


def test_item_to_dict_contract_shape() -> None:
    data = item_to_dict(skana_item())
    assert data["id"] == f"de:{SKANA}"
    assert data["name"] == "Skana"
    assert data["category"] == "weapon"
    assert data["mastery_requirement"] == 0
    assert data["is_mastery_counted"] is True
    assert data["mastery_policy"] == {
        "kind": "per_rank",
        "max_rank": 30,
        "points_per_rank": 100,
        "credit_gate": "none",
        "rank_unlock": "fixed",
    }
    assert data["external_ids"] == [
        {"source": "de", "external_id": SKANA, "external_name": "Skana"},
        {"source": "wiki", "external_id": "Skana", "external_name": "Skana"},
    ]
    assert list(data["provenance"]) == sorted(data["provenance"])


def test_item_to_dict_omits_none_optionals() -> None:
    data = item_to_dict(skana_item())
    for optional in ("name_en", "description", "variant", "wiki_page", "icon_id"):
        assert optional not in data


def test_serialize_deterministic() -> None:
    snapshot = sample_snapshot()
    assert serialize(snapshot) == serialize(snapshot)


def test_serialize_final_newline_and_utf8() -> None:
    text = serialize(sample_snapshot())
    assert text.endswith("\n")
    json.loads(text)


def test_build_snapshot_sorts_items() -> None:
    other = CatalogItem(
        id="de:/Lotus/Zzz",
        name="Zzz",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", "/Lotus/Zzz"),),
        provenance={"name": SourceReference("de", "/Lotus/Zzz")},
    )
    snapshot = build_snapshot([other, skana_item()], [sample_source()])
    assert [item.id for item in snapshot.items] == sorted(
        [item.id for item in snapshot.items]
    )
    assert snapshot.items[0] == skana_item()


def test_validate_fixture_snapshot_ok() -> None:
    de_records, wiki_records = load_records(FIXTURES)
    match = match_records(de_records, wiki_records)
    items = [normalize_item(de, wiki) for de, wiki in match.items]
    sources = load_source_metadata(FIXTURES)
    snapshot = build_snapshot(items, sources, generated_at="2026-08-26T12:00:00Z")
    assert len(items) == 12
    assert len(match.unmatched) == 3
    assert validate_snapshot(snapshot) == ()


def _rules(snapshot: Snapshot) -> set[SnapshotRule]:
    return {v.rule for v in validate_snapshot(snapshot)}


def test_validate_schema_version() -> None:
    snapshot = Snapshot(
        schema_version=2,
        generated_at="2026-08-26T12:00:00Z",
        sources=(sample_source(),),
        items=(skana_item(),),
    )
    assert SnapshotRule.SCHEMA_VERSION in _rules(snapshot)


def test_validate_timestamp() -> None:
    assert SnapshotRule.TIMESTAMP in _rules(
        sample_snapshot(generated_at="2026-08-26T12:00:00")
    )
    assert SnapshotRule.TIMESTAMP in _rules(sample_snapshot(generated_at="garbageZ"))
    assert SnapshotRule.TIMESTAMP not in _rules(
        sample_snapshot(generated_at="2026-08-26T12:00:00.123Z")
    )


def test_validate_duplicate_id() -> None:
    snapshot = sample_snapshot(items=[skana_item(), skana_item()])
    assert SnapshotRule.DUPLICATE_ID in _rules(snapshot)


def test_validate_item_order() -> None:
    zzz = CatalogItem(
        id="de:/Lotus/Zzz",
        name="Zzz",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", "/Lotus/Zzz"),),
        provenance={"name": SourceReference("de", "/Lotus/Zzz")},
    )
    snapshot = Snapshot(
        schema_version=SCHEMA_VERSION,
        generated_at="2026-08-26T12:00:00Z",
        sources=(sample_source(),),
        items=(zzz, skana_item()),
    )
    assert SnapshotRule.ITEM_ORDER in _rules(snapshot)


def test_validate_duplicate_external_id() -> None:
    item_a = CatalogItem(
        id="de:/Lotus/A",
        name="A",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("wiki", "Shared"),),
        provenance={"name": SourceReference("de", "/Lotus/A")},
    )
    item_b = CatalogItem(
        id="de:/Lotus/B",
        name="B",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("wiki", "Shared"),),
        provenance={"name": SourceReference("de", "/Lotus/B")},
    )
    snapshot = sample_snapshot(items=[item_a, item_b])
    assert SnapshotRule.DUPLICATE_EXTERNAL_ID in _rules(snapshot)


def test_validate_empty_source() -> None:
    bad_source = SourceMetadata(
        name="", url="", revision="", retrieved_at="", sha256=""
    )
    snapshot = sample_snapshot(sources=[bad_source])
    assert SnapshotRule.EMPTY_SOURCE in _rules(snapshot)


def test_validate_counted_none() -> None:
    item = CatalogItem(
        id="de:/Lotus/Ignored",
        name="Ignored",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.NONE, 0, 0, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", "/Lotus/Ignored"),),
        provenance={"name": SourceReference("de", "/Lotus/Ignored")},
    )
    snapshot = sample_snapshot(items=[item])
    assert SnapshotRule.COUNTED_NONE in _rules(snapshot)


def test_validate_invalid_provenance() -> None:
    item = CatalogItem(
        id="de:/Lotus/X",
        name="X",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", "/Lotus/X"),),
        provenance={"name": SourceReference("unknown", "/Lotus/X")},
    )
    snapshot = sample_snapshot(items=[item])
    assert SnapshotRule.PROVENANCE in _rules(snapshot)


def test_validate_negative_mastery_requirement() -> None:
    item = CatalogItem(
        id="de:/Lotus/Y",
        name="Y",
        category="weapon",
        mastery_policy=MasteryPolicy(
            MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
        ),
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", "/Lotus/Y"),),
        provenance={"name": SourceReference("de", "/Lotus/Y")},
        mastery_requirement=-1,
    )
    snapshot = sample_snapshot(items=[item])
    assert SnapshotRule.INVALID_VALUE in _rules(snapshot)


def test_validate_ok_with_violations_absent() -> None:
    assert validate_snapshot(sample_snapshot()) == ()
