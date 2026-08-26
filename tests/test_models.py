from dataclasses import FrozenInstanceError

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


def test_enum_values_match_contract() -> None:
    assert MasteryKind.PER_RANK.value == "per_rank"
    assert MasteryKind.NONE.value == "none"
    assert CreditGate.NONE.value == "none"
    assert CreditGate.GILDED.value == "gilded"
    assert RankUnlock.FIXED.value == "fixed"
    assert RankUnlock.FORMA_PLUS_TWO.value == "forma_plus_two"


def test_mastery_policy_valid() -> None:
    policy = MasteryPolicy(
        kind=MasteryKind.PER_RANK,
        max_rank=30,
        points_per_rank=100,
        credit_gate=CreditGate.NONE,
        rank_unlock=RankUnlock.FIXED,
    )
    assert policy.max_rank == 30
    assert policy.points_per_rank == 100


def test_mastery_policy_rejects_zero_max_rank_for_per_rank() -> None:
    with pytest.raises(ValueError):
        MasteryPolicy(
            MasteryKind.PER_RANK, 0, 100, CreditGate.NONE, RankUnlock.FIXED
        )


def test_mastery_policy_rejects_zero_points_for_per_rank() -> None:
    with pytest.raises(ValueError):
        MasteryPolicy(
            MasteryKind.PER_RANK, 30, 0, CreditGate.NONE, RankUnlock.FIXED
        )


def test_mastery_policy_rejects_negative_values() -> None:
    with pytest.raises(ValueError):
        MasteryPolicy(
            MasteryKind.PER_RANK, -1, 100, CreditGate.NONE, RankUnlock.FIXED
        )
    with pytest.raises(ValueError):
        MasteryPolicy(
            MasteryKind.PER_RANK, 30, -5, CreditGate.NONE, RankUnlock.FIXED
        )


def test_mastery_policy_none_allows_zero() -> None:
    policy = MasteryPolicy(
        MasteryKind.NONE, 0, 0, CreditGate.NONE, RankUnlock.FIXED
    )
    assert policy.kind is MasteryKind.NONE


def test_dataclasses_are_frozen() -> None:
    policy = MasteryPolicy(
        MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
    )
    with pytest.raises(FrozenInstanceError):
        policy.max_rank = 40


def test_external_id_equality() -> None:
    skana = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"
    assert ExternalId("de", skana) == ExternalId("de", skana)
    assert ExternalId("de", skana) != ExternalId("wiki", "Skana")


def test_catalog_item_build() -> None:
    skana = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"
    policy = MasteryPolicy(
        kind=MasteryKind.PER_RANK,
        max_rank=30,
        points_per_rank=100,
        credit_gate=CreditGate.NONE,
        rank_unlock=RankUnlock.FIXED,
    )
    item = CatalogItem(
        id=f"de:{skana}",
        name="Skana",
        category="weapon",
        mastery_policy=policy,
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", skana, "Skana"),),
        provenance={"name": SourceReference("de", skana)},
        mastery_requirement=0,
    )
    assert item.id == f"de:{skana}"
    assert item.mastery_policy is policy
    assert item.external_ids[0] == ExternalId("de", skana, "Skana")
    assert item.provenance["name"] == SourceReference("de", skana)
    assert item.mastery_requirement == 0
    assert item.name_en is None
    assert item.wiki_page is None
