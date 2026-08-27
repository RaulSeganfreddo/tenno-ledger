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
    assert len(overrides.aliases) == 3
    assert len(overrides.mastery_requirement_overrides) == 3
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
