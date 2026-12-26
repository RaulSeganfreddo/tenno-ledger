import dataclasses
import json
from pathlib import Path

import pytest

from tenno_ledger.data import normalize as normalize_mod
from tenno_ledger.data.normalize import (
    ConflictingSourceValues,
    ExcludedDisposition,
    ExcludedRecord,
    MissingRankData,
    UnclassifiableItem,
    UnknownMasteryPolicy,
    derive_category,
    dedupe_wiki_records,
    disposition_for,
    find_name_only_candidates,
    is_excluded,
    match_records,
    normalize_item,
)
from tenno_ledger.data.overrides import (
    ComponentFamily,
    CountedOverride,
    Overrides,
    RecordExclusion,
    load_overrides,
)
from tenno_ledger.data.public_export import DeRecord, parse_record
from tenno_ledger.data.wiki import WikiRecord, parse_extract
from tenno_ledger.models import CreditGate, ExternalId, MasteryKind, RankUnlock

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "raw"
OVERRIDES_PATH = (
    Path(__file__).resolve().parents[1]
    / "tenno_ledger"
    / "resources"
    / "catalog-overrides.json"
)

SKANA = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword"


def load_reviewed_overrides():
    """The reviewed disposition file shipped with the application."""
    return load_overrides(OVERRIDES_PATH)


def load_de(stem: str) -> DeRecord:
    raw = json.loads((FIXTURES / f"{stem}.json").read_text())
    return parse_record(raw)


def load_wiki(stem: str):
    raw = json.loads((FIXTURES / f"wiki_{stem}.json").read_text())
    return parse_extract(raw)


def normalize(stem: str):
    return normalize_item(load_de(stem), load_wiki(stem))


def test_parse_conversions() -> None:
    de = load_de("weapon_skana")
    assert de.unique_name == SKANA
    assert de.mastery_req == 0
    assert de.max_level_cap is None
    wiki = load_wiki("weapon_skana")
    assert wiki.internal_name == SKANA
    assert wiki.max_rank == 30
    assert wiki.mastery == 0
    assert wiki.class_ == "Sword"
    assert load_de("companion_taxon").mastery_req is None


def test_skana_standard_weapon() -> None:
    item = normalize("weapon_skana")
    assert item.id == f"de:{SKANA}"
    assert item.name == "Skana"
    assert item.category == "weapon"
    assert item.subcategory == "melee"
    assert item.mastery_requirement == 0
    assert item.is_mastery_counted is True
    assert item.is_modular is False
    policy = item.mastery_policy
    assert policy.kind is MasteryKind.PER_RANK
    assert policy.max_rank == 30
    assert policy.points_per_rank == 100
    assert policy.credit_gate is CreditGate.NONE
    assert policy.rank_unlock is RankUnlock.FIXED
    assert item.external_ids == (
        ExternalId("de", SKANA, "Skana"),
        ExternalId("wiki", SKANA, "Skana"),
    )
    assert set(item.provenance) == {
        "name",
        "category",
        "mastery_requirement",
        "mastery_policy",
    }
    assert item.provenance["mastery_policy"].source == "wiki"


def test_kuva_ogris_rank40() -> None:
    item = normalize("weapon_kuva_ogris")
    assert item.category == "weapon"
    assert item.subcategory == "primary"
    assert item.mastery_requirement == 15
    assert item.mastery_policy.max_rank == 40
    assert item.mastery_policy.points_per_rank == 100
    assert item.mastery_policy.rank_unlock is RankUnlock.FORMA_PLUS_TWO


def test_excalibur_warframe() -> None:
    item = normalize("warframe_excalibur")
    assert item.category == "warframe"
    assert item.subcategory is None
    assert item.mastery_policy.points_per_rank == 200
    assert item.mastery_policy.max_rank == 30
    assert item.mastery_policy.rank_unlock is RankUnlock.FIXED


def test_voidrig_necramech() -> None:
    item = normalize("necramech_voidrig")
    assert item.category == "necramech"
    assert item.mastery_policy.points_per_rank == 200
    assert item.mastery_policy.max_rank == 40
    assert item.mastery_policy.rank_unlock is RankUnlock.FORMA_PLUS_TWO
    assert item.mastery_requirement == 0


def test_taxon_companion_reviewed_constant_rank() -> None:
    item = normalize("companion_taxon")
    assert item.category == "companion"
    assert item.mastery_policy.points_per_rank == 200
    assert item.mastery_policy.max_rank == 30
    assert item.mastery_requirement is None
    assert "mastery_requirement" not in item.provenance
    assert item.provenance["mastery_policy"].source == "reviewed"


def test_verglas_companion_weapon() -> None:
    item = normalize("sentinel_weapon_verglas")
    assert item.category == "companion_weapon"
    assert item.subcategory is None
    assert item.mastery_policy.points_per_rank == 100
    assert item.mastery_policy.max_rank == 30


def test_artemis_bow_exalted_is_uncounted() -> None:
    """Exalted weapons stay visible but never earn Mastery."""
    overrides = load_reviewed_overrides()
    item = normalize_item(
        load_de("exalted_artemis_bow"),
        load_wiki("exalted_artemis_bow"),
        overrides=overrides,
    )
    assert item.category == "weapon"
    assert item.subcategory == "exalted"
    assert item.is_mastery_counted is False
    assert item.mastery_policy.kind is MasteryKind.NONE
    assert item.mastery_policy.points_per_rank == 0
    assert item.mastery_policy.max_rank == 30


def test_modular_component_is_excluded() -> None:
    """A Zaw grip is a component and must never become a catalog item."""
    overrides = load_reviewed_overrides()
    with pytest.raises(ExcludedRecord, match="strike"):
        normalize_item(load_de("part_zaw_grip"), None, overrides=overrides)


def test_k_drive_board_is_a_de_only_item() -> None:
    """The board has no wiki entry but is still Mastery-bearing."""
    overrides = load_reviewed_overrides()
    item = normalize_item(load_de("part_kdrive_deck"), None, overrides=overrides)
    assert item.category == "modular"
    assert item.subcategory == "k_drive"
    assert item.is_modular is True
    assert item.mastery_policy.points_per_rank == 200
    assert item.mastery_policy.credit_gate is CreditGate.NONE
    assert item.mastery_policy.max_rank == 30


@pytest.mark.parametrize(
    ("unique_name", "gate"),
    [
        ("/Lotus/Powersuits/Brysko/Hound/BryskoHoundSuit", CreditGate.NONE),
        ("/Lotus/Powersuits/Other/Hound/OtherHoundSuit", CreditGate.GILDED),
    ],
)
def test_only_the_hound_of_a_warframe_kit_needs_no_gilding(unique_name, gate) -> None:
    """Laika comes with Brysko; other Hounds are built and must be gilded."""
    de = parse_record(
        {
            "uniqueName": unique_name,
            "name": "Laika",
            "productCategory": "SpecialItems",
        }
    )
    wiki = WikiRecord(
        internal_name=unique_name,
        name="Laika",
        link="Laika",
        family=None,
        class_=None,
        slot=None,
        type="Hound",
        mastery=0,
        max_rank=None,
    )
    item = normalize_item(de, wiki, overrides=load_reviewed_overrides())
    assert item.category == "companion"
    assert item.is_mastery_counted is True
    assert item.mastery_policy.points_per_rank == 200
    assert item.mastery_policy.credit_gate is gate


def test_odonata_display_name_cleaned() -> None:
    item = normalize("archwing_odonata")
    assert item.category == "archwing"
    assert item.name == "Odonata"
    assert item.mastery_policy.points_per_rank == 200


def test_amp_prism_modular_gilded() -> None:
    item = normalize("part_amp_prism")
    assert item.category == "modular"
    assert item.subcategory == "amp"
    assert item.is_modular is True
    assert item.mastery_policy.credit_gate is CreditGate.GILDED
    assert item.mastery_policy.max_rank == 30


def test_match_records_pairs_by_id() -> None:
    de_stems = [
        "weapon_skana",
        "weapon_braton",
        "weapon_kuva_ogris",
        "weapon_tenet_agendus",
        "weapon_coda_hema",
        "warframe_excalibur",
        "archwing_odonata",
        "necramech_voidrig",
        "companion_taxon",
        "sentinel_weapon_verglas",
        "exalted_artemis_bow",
        "part_amp_prism",
        "part_zaw_grip",
        "part_kitgun_handle",
        "part_kdrive_deck",
    ]
    de_records = [load_de(stem) for stem in de_stems]
    wiki_records = [load_wiki(stem) for stem in de_stems if (FIXTURES / f"wiki_{stem}.json").exists()]
    result = match_records(de_records, wiki_records)
    assert len(result.items) == 12
    assert {de.unique_name for de, _ in result.items} == {
        de.unique_name for de in de_records
    } - {load_de("part_zaw_grip").unique_name, load_de("part_kitgun_handle").unique_name, load_de("part_kdrive_deck").unique_name}
    assert {de.unique_name for de in result.unmatched} == {
        load_de("part_zaw_grip").unique_name,
        load_de("part_kitgun_handle").unique_name,
        load_de("part_kdrive_deck").unique_name,
    }


def test_unmatched_reported_not_dropped() -> None:
    result = match_records([load_de("part_kdrive_deck")], [])
    assert result.items == ()
    assert [de.unique_name for de in result.unmatched] == [
        load_de("part_kdrive_deck").unique_name
    ]


def test_unknown_category_fails_closed() -> None:
    de = DeRecord(
        unique_name="/Lotus/Mystery/Item",
        name="Mystery",
        description=None,
        mastery_req=None,
        product_category=None,
        slot=None,
        max_level_cap=None,
    )
    with pytest.raises(UnclassifiableItem):
        normalize_item(de, None)


def test_unknown_policy_fails_closed(monkeypatch) -> None:
    monkeypatch.delitem(normalize_mod.POLICIES, "warframe")
    with pytest.raises(UnknownMasteryPolicy):
        normalize("warframe_excalibur")


def test_conflicting_max_rank_fails_closed() -> None:
    de = dataclasses.replace(load_de("weapon_skana"), max_level_cap=40)
    with pytest.raises(ConflictingSourceValues):
        normalize_item(de, load_wiki("weapon_skana"))


def test_conflicting_mastery_requirement_fails_closed() -> None:
    de = dataclasses.replace(load_de("weapon_skana"), mastery_req=5)
    with pytest.raises(ConflictingSourceValues):
        normalize_item(de, load_wiki("weapon_skana"))


def test_missing_rank_data_fails_closed() -> None:
    de = load_de("warframe_excalibur")
    wiki = dataclasses.replace(load_wiki("warframe_excalibur"), max_rank=None)
    with pytest.raises(MissingRankData):
        normalize_item(de, wiki)


def archwing_wiki(slot: str, max_rank: int = 30) -> WikiRecord:
    return WikiRecord(
        internal_name="/Lotus/Test/ArchwingWeapon",
        name="Test Archgun",
        link="Test Archgun",
        family=None,
        class_="Rifle",
        slot=slot,
        type=None,
        mastery=0,
        max_rank=max_rank,
    )


def test_archwing_weapon_derive_from_wiki_slot() -> None:
    for slot, expected_sub in (
        ("Archgun", "archgun"),
        ("Archgun (Atmosphere)", "archgun"),
        ("Archmelee", "archmelee"),
    ):
        wiki = archwing_wiki(slot)
        assert derive_category(load_de("weapon_skana"), wiki) == (
            "archwing_weapon",
            expected_sub,
        )


def test_archwing_weapon_derive_from_de_product_category() -> None:
    for product, expected in (
        ("SpaceGuns", ("archwing_weapon", "archgun")),
        ("SpaceMelee", ("archwing_weapon", "archmelee")),
    ):
        de = dataclasses.replace(load_de("weapon_skana"), product_category=product)
        assert derive_category(de, None) == expected


def test_archwing_weapon_policy_standard() -> None:
    item = normalize_item(load_de("weapon_skana"), archwing_wiki("Archgun"))
    assert item.category == "archwing_weapon"
    assert item.subcategory == "archgun"
    assert item.mastery_policy.points_per_rank == 100
    assert item.mastery_policy.max_rank == 30
    assert item.mastery_policy.rank_unlock is RankUnlock.FIXED


def test_archwing_weapon_rank40_forma_plus_two() -> None:
    item = normalize_item(load_de("weapon_skana"), archwing_wiki("Archgun", max_rank=40))
    assert item.mastery_policy.max_rank == 40
    assert item.mastery_policy.rank_unlock is RankUnlock.FORMA_PLUS_TWO


def test_is_excluded_crewship_weapons() -> None:
    de = dataclasses.replace(load_de("weapon_skana"), product_category="CrewShipWeapons")
    assert is_excluded(de) == "Railjack armaments do not award Mastery"


def test_is_excluded_normal_weapon() -> None:
    assert is_excluded(load_de("weapon_skana")) is None


def test_mastery_requirement_override_resolves_conflict() -> None:
    de = dataclasses.replace(load_de("weapon_skana"), mastery_req=1)
    wiki = dataclasses.replace(load_wiki("weapon_skana"), mastery=2)
    with pytest.raises(ConflictingSourceValues):
        normalize_item(de, wiki)
    item = normalize_item(
        de, wiki, mastery_requirement_overrides={f"de:{SKANA}": 2}
    )
    assert item.mastery_requirement == 2
    assert item.provenance["mastery_requirement"].source == "reviewed"


def test_mastery_requirement_override_applies_without_conflict() -> None:
    item = normalize_item(
        load_de("weapon_skana"),
        load_wiki("weapon_skana"),
        mastery_requirement_overrides={f"de:{SKANA}": 5},
    )
    assert item.mastery_requirement == 5
    assert item.provenance["mastery_requirement"].source == "reviewed"


def test_dedupe_wiki_records_keeps_first() -> None:
    first = WikiRecord(
        internal_name="/Lotus/A",
        name="A",
        link="A",
        family=None,
        class_=None,
        slot=None,
        type=None,
        mastery=None,
        max_rank=None,
    )
    duplicate = WikiRecord(
        internal_name="/Lotus/A",
        name="A (Atmosphere)",
        link="A (Atmosphere)",
        family=None,
        class_=None,
        slot=None,
        type=None,
        mastery=None,
        max_rank=None,
    )
    kept, dropped = dedupe_wiki_records([first, duplicate])
    assert kept == [first]
    assert dropped == 1


def _wiki(internal_name: str, name: str) -> WikiRecord:
    return WikiRecord(
        internal_name=internal_name,
        name=name,
        link=name,
        family=None,
        class_=None,
        slot=None,
        type=None,
        mastery=None,
        max_rank=None,
    )


def test_name_only_possible_match_is_reported_not_applied() -> None:
    """Name equality produces a diagnostic, never a match."""
    de = load_de("weapon_skana")  # Skana, uniqueName /Lotus/.../LongSword
    other = parse_record(
        {
            "uniqueName": "/Lotus/Weapons/Tenno/Melee/LongSword/SkanaPrime",
            "name": "Skana",
            "productCategory": "Melee",
        }
    )
    wiki = _wiki("/Lotus/Weapons/Tenno/Melee/LongSword/SkanaPrimeWrapper", "Skana")
    candidates = find_name_only_candidates([de, other], [wiki])
    assert [(c.de_unique_name, c.wiki_internal_name) for c in candidates] == [
        (de.unique_name, wiki.internal_name),
        (other.unique_name, wiki.internal_name),
    ]
    # match_records still pairs only by internal name: both stay unmatched.
    result = match_records([de, other], [wiki])
    assert result.items == ()
    assert [record.unique_name for record in result.unmatched] == [
        de.unique_name,
        other.unique_name,
    ]


def test_name_only_candidates_skip_agreeing_internal_names() -> None:
    de = load_de("weapon_skana")
    wiki = load_wiki("weapon_skana")
    assert find_name_only_candidates([de], [wiki]) == ()


def _wiki_record(internal_name: str, name: str, *, flag=None, class_=None, slot=None):
    return WikiRecord(
        internal_name=internal_name,
        name=name,
        link=name,
        family=None,
        class_=class_,
        slot=slot,
        type=None,
        mastery=None,
        max_rank=30,
        ignore_in_mastery_count=flag,
    )


def test_dedupe_prefers_the_entry_that_is_not_ignored() -> None:
    """The Wiki repeats internal names for a second weapon mode."""
    atmosphere = _wiki_record("/Lotus/A", "Corvas (Atmosphere)", flag=True)
    space = _wiki_record("/Lotus/A", "Corvas", flag=None)
    kept, dropped = dedupe_wiki_records([atmosphere, space])
    assert [record.name for record in kept] == ["Corvas"]
    assert dropped == 1
    # Order is preserved and an unflagged entry later in the list wins.
    kept, _ = dedupe_wiki_records([space, atmosphere])
    assert [record.name for record in kept] == ["Corvas"]


def test_wiki_ignore_flag_marks_the_item_uncounted() -> None:
    """A surviving ignored entry stays visible but earns nothing."""
    de = parse_record(
        {
            "uniqueName": "/Lotus/A",
            "name": "Oddity",
            "productCategory": "LongGuns",
        }
    )
    wiki = _wiki_record("/Lotus/A", "Oddity", flag=True, class_="Rifle", slot="Primary")
    item = normalize_item(de, wiki)
    assert item.is_mastery_counted is False
    assert item.mastery_policy.kind is MasteryKind.NONE


def test_reviewed_counted_override_beats_the_wiki_flag() -> None:
    de = parse_record(
        {
            "uniqueName": "/Lotus/A",
            "name": "Oddity",
            "productCategory": "LongGuns",
        }
    )
    wiki = _wiki_record("/Lotus/A", "Oddity", flag=True, class_="Rifle", slot="Primary")
    overrides = Overrides(
        counted_overrides=(
            CountedOverride(de_external_id="/Lotus/A", reason="Reviewed"),
        )
    )
    item = normalize_item(de, wiki, overrides=overrides)
    assert item.is_mastery_counted is True
    assert item.mastery_policy.points_per_rank == 100


def test_explicit_record_exclusion_beats_the_family_default() -> None:
    """A reviewed record decision wins over a component family rule."""
    de = parse_record(
        {
            "uniqueName": "/Lotus/Types/Vehicles/Hoverboard/Parts/BoardDeck",
            "name": "Board",
            "productCategory": "Pistols",
        }
    )
    family = ComponentFamily(
        name="k_drive",
        de_path_marker="/Hoverboard",
        mastery_component_marker="Deck",
        category="modular",
        subcategory="k_drive",
        points_per_rank=200,
        max_rank=30,
        credit_gate="none",
        component_reason="Only the board counts.",
    )
    overrides = Overrides(
        component_families=(family,),
        excluded_de_records=(
            RecordExclusion(de_external_id=de.unique_name, reason="Reviewed out"),
        ),
    )
    disposition = disposition_for(de, None, overrides)
    assert isinstance(disposition, ExcludedDisposition)
    assert disposition.reason == "Reviewed out"


def test_component_family_default_excludes_other_components() -> None:
    family = ComponentFamily(
        name="k_drive",
        de_path_marker="/Hoverboard",
        mastery_component_marker="Deck",
        category="modular",
        subcategory="k_drive",
        points_per_rank=200,
        max_rank=30,
        credit_gate="none",
        component_reason="Only the board counts.",
    )
    overrides = Overrides(component_families=(family,))
    jet = parse_record(
        {
            "uniqueName": "/Lotus/Types/Vehicles/Hoverboard/Parts/JetEngine",
            "name": "Jet",
            "productCategory": "Pistols",
        }
    )
    disposition = disposition_for(jet, None, overrides)
    assert isinstance(disposition, ExcludedDisposition)
    assert disposition.reason == "Only the board counts."
