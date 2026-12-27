import json
from pathlib import Path

import pytest

from tenno_ledger.data.normalize import (
    ConflictingSourceValues,
    apply_aliases,
    match_records,
)
from tenno_ledger.data.overrides import Alias, load_overrides
from tenno_ledger.data.public_export import DeRecord
from tenno_ledger.data.wiki import WikiRecord

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OVERRIDES_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"


def test_load_overrides_real_file() -> None:
    overrides = load_overrides(OVERRIDES_PATH)
    wyrm = next(a for a in overrides.aliases if "PrimeWyrm" in a.de_external_id)
    assert wyrm.wiki_link == "Wyrm/Prime"
    assert wyrm.reason
    furis = next(
        o
        for o in overrides.mastery_requirement_overrides
        if "AutoPistol" in o.item_id
    )
    assert furis.mastery_requirement == 2
    assert furis.reason
    # Every reviewed entry carries a reason, and the disposition tables
    # that the catalog depends on are present.
    for alias in overrides.aliases:
        assert alias.reason
    for override in overrides.mastery_requirement_overrides:
        assert override.reason
    assert overrides.component_families, "modular families are required"
    assert overrides.excluded_de_records, "reviewed exclusions are required"
    assert overrides.excluded_wiki_classes, "wiki-class exclusions are required"
    assert overrides.gilded_companion_types, "companion gilding rules are required"
    for entry in overrides.component_families:
        assert entry.reason if hasattr(entry, "reason") else entry.component_reason
        assert entry.evidence, f"{entry.name} needs evidence"
    for entry in overrides.excluded_wiki_classes:
        assert entry.reason and entry.evidence
    for entry in overrides.reviewed_items + overrides.unlinked_de_records:
        assert entry.reason and entry.evidence


def test_component_family_rules_are_ordered_and_specific() -> None:
    overrides = load_overrides(OVERRIDES_PATH)
    families = {family.name for family in overrides.component_families}
    assert {"zaw", "kitgun", "amp", "k_drive", "moa", "hound"} <= families
    kdrive = next(f for f in overrides.component_families if f.name == "k_drive")
    assert kdrive.points_per_rank == 200
    assert kdrive.credit_gate == "none"
    moa = next(f for f in overrides.component_families if f.name == "moa")
    assert moa.credit_gate == "gilded"
    assert moa.max_rank == 30


def test_load_overrides_rejects_unknown_schema(tmp_path: Path) -> None:
    path = tmp_path / "overrides.json"
    path.write_text(json.dumps({"schema_version": 99}))
    with pytest.raises(ValueError):
        load_overrides(path)


def test_apply_aliases_corrects_internal_name() -> None:
    de = DeRecord(
        unique_name="/Lotus/PrimeWyrmPowerSuit",
        name="Wyrm Prime",
        description=None,
        mastery_req=None,
        product_category="Sentinels",
        slot=None,
        max_level_cap=None,
    )
    wyrm = WikiRecord(
        internal_name="/Lotus/WyrmPowerSuit",
        name="Wyrm",
        link="Wyrm",
        family=None,
        class_=None,
        slot=None,
        type="Sentinel",
        mastery=None,
        max_rank=None,
    )
    wyrm_prime = WikiRecord(
        internal_name="/Lotus/WyrmPowerSuit",
        name="Wyrm Prime",
        link="Wyrm/Prime",
        family=None,
        class_=None,
        slot=None,
        type="Sentinel",
        mastery=None,
        max_rank=None,
    )
    alias = Alias(
        de_external_id="/Lotus/PrimeWyrmPowerSuit",
        wiki_link="Wyrm/Prime",
        reason="test",
    )
    corrected = apply_aliases([de], [wyrm, wyrm_prime], [alias])
    by_link = {record.link: record for record in corrected}
    assert by_link["Wyrm/Prime"].internal_name == "/Lotus/PrimeWyrmPowerSuit"
    assert by_link["Wyrm"].internal_name == "/Lotus/WyrmPowerSuit"
    result = match_records([de], corrected)
    assert len(result.items) == 1
    assert result.items[0][1] is by_link["Wyrm/Prime"]


def test_apply_aliases_inactive_without_de_record() -> None:
    de = DeRecord(
        unique_name="/Lotus/Other",
        name="Other",
        description=None,
        mastery_req=None,
        product_category=None,
        slot=None,
        max_level_cap=None,
    )
    wiki = WikiRecord(
        internal_name="/Lotus/QuassusWiki",
        name="Quassus Prime",
        link="Quassus Prime",
        family=None,
        class_=None,
        slot=None,
        type=None,
        mastery=None,
        max_rank=None,
    )
    alias = Alias(
        de_external_id="/Lotus/PrimeQuassusWeapon",
        wiki_link="Quassus Prime",
        reason="test",
    )
    corrected = apply_aliases([de], [wiki], [alias])
    assert corrected[0].internal_name == "/Lotus/QuassusWiki"


def test_apply_aliases_fails_closed_on_missing_link() -> None:
    de = DeRecord(
        unique_name="/Lotus/PrimeQuassusWeapon",
        name="Quassus Prime",
        description=None,
        mastery_req=None,
        product_category=None,
        slot=None,
        max_level_cap=None,
    )
    alias = Alias(
        de_external_id="/Lotus/PrimeQuassusWeapon",
        wiki_link="Quassus Prime",
        reason="test",
    )

    with pytest.raises(ConflictingSourceValues):
        apply_aliases([de], [], [alias])


def test_reviewed_mastery_source_entries() -> None:
    overrides = load_overrides(OVERRIDES_PATH)
    intrinsics = {entry.identifier: entry for entry in overrides.intrinsics}
    assert len(intrinsics) == 9
    assert sum(entry.group == "Railjack" for entry in intrinsics.values()) == 5
    assert sum(entry.group == "Drifter" for entry in intrinsics.values()) == 4
    assert all(
        (entry.max_level, entry.points_per_level) == (10, 1500)
        and entry.reason
        and entry.evidence
        for entry in intrinsics.values()
    )
    (alias,) = overrides.source_aliases
    assert alias.external_id == "PlutoToSednaJunction"
    assert alias.target_external_id == "ErisToSednaJunction"
    identifiers = [
        identifier
        for entry in overrides.missions_without_mastery
        for identifier in entry.identifiers
    ]
    assert len(identifiers) == len(set(identifiers)) == 42
    assert {"SolNode254", "SolNode255", "SolNode256"} <= set(identifiers)
    assert overrides.star_chart_maximum.points == 29569
