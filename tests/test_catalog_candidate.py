"""Tests for the shared catalog candidate pipeline."""

import dataclasses
from pathlib import Path

import pytest

from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import (
    ConflictingSourceValues,
    DuplicateDeRecordsError,
    RecordNormalizationError,
    SnapshotValidationError,
    UnclassifiedRecordsError,
    build_catalog_candidate,
)
from tenno_ledger.data.overrides import UnlinkedRecord, load_overrides
from tenno_ledger.data.public_export import DeRecord, parse_record
from tenno_ledger.data.source_cache import load_records as load_cached_records
from tenno_ledger.data.wiki import WikiRecord
from tenno_ledger.models import CreditGate, MasteryKind, MasteryPolicy, RankUnlock
from tenno_ledger.snapshot import SnapshotRule, validate_snapshot

from test_source_cache import sample_cache

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "raw"
OVERRIDES_PATH = ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"

GENERATED_AT = "2026-09-01T00:00:00Z"


def fixture_candidate(generated_at: str = GENERATED_AT):
    de_records, wiki_records = load_records(FIXTURES)
    return build_catalog_candidate(
        de_records,
        wiki_records,
        load_overrides(OVERRIDES_PATH),
        load_source_metadata(FIXTURES),
        generated_at=generated_at,
    )


def mystery_record() -> DeRecord:
    """A DE record no reviewed rule covers."""
    return DeRecord(
        unique_name="/Lotus/Mystery/Item",
        name="Mystery",
        description=None,
        mastery_req=None,
        product_category=None,
        slot=None,
        max_level_cap=None,
    )


def test_builds_a_valid_candidate_from_fixtures() -> None:
    candidate = fixture_candidate()
    assert validate_snapshot(candidate.snapshot) == ()
    assert candidate.item_count == 14
    assert candidate.reviewed_item_count == 1
    assert candidate.item_count == len(candidate.snapshot.items)
    assert candidate.uncounted_count == 1
    assert candidate.matched_count == 12
    assert candidate.excluded_count == 2
    assert candidate.wiki_duplicates_dropped == 0
    assert candidate.identical_de_duplicates_dropped == 0
    assert candidate.snapshot.generated_at == GENERATED_AT


def test_generated_at_only_changes_the_timestamp() -> None:
    """Two builds differ only in the caller-supplied timestamp."""
    first = fixture_candidate("2026-09-01T00:00:00Z")
    second = fixture_candidate("2026-09-02T12:30:00Z")
    assert second.snapshot.generated_at == "2026-09-02T12:30:00Z"
    assert dataclasses.replace(second.snapshot, generated_at="") == dataclasses.replace(
        first.snapshot, generated_at=""
    )


def test_builds_a_candidate_from_the_source_cache(tmp_path: Path) -> None:
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    candidate = build_catalog_candidate(
        cached.de_records,
        cached.wiki_records,
        load_overrides(OVERRIDES_PATH),
        cached.sources,
        generated_at=GENERATED_AT,
    )
    assert [item.name for item in candidate.snapshot.items] == [
        "Plexus",
        "Skana",
        "Braton",
    ]
    assert candidate.item_count == 3
    assert candidate.matched_count == 2
    assert candidate.uncounted_count == 0
    assert candidate.excluded_count == 0
    assert validate_snapshot(candidate.snapshot) == ()


def test_plexus_is_a_counted_reviewed_item() -> None:
    plexus = next(
        item for item in fixture_candidate().snapshot.items if item.name == "Plexus"
    )
    assert plexus.id == "de:/Lotus/Types/Game/CrewShip/RailJack/DefaultHarness"
    assert plexus.is_mastery_counted
    assert plexus.mastery_policy == MasteryPolicy(
        MasteryKind.PER_RANK, 30, 200, CreditGate.NONE, RankUnlock.FIXED
    )
    assert {reference.source for reference in plexus.provenance.values()} == {
        "reviewed"
    }


def test_reviewed_item_that_a_source_now_ships_blocks_the_build(
    tmp_path: Path,
) -> None:
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    overrides = load_overrides(OVERRIDES_PATH)
    stale = dataclasses.replace(
        overrides.reviewed_items[0],
        de_external_id=cached.de_records[0].unique_name,
    )
    with pytest.raises(ConflictingSourceValues, match="reviewed item"):
        build_catalog_candidate(
            cached.de_records,
            cached.wiki_records,
            dataclasses.replace(overrides, reviewed_items=(stale,)),
            cached.sources,
        )


MANDONEL = parse_record(
    {
        "uniqueName": (
            "/Lotus/Weapons/Tenno/Archwing/Primary/TnConcreteArchgun/"
            "TnConcreteArchgunWeapon"
        ),
        "name": "Mandonel",
        "masteryReq": 10,
        "productCategory": "SpaceGuns",
    }
)


# The Wiki identifies the Mandonel since 2026-12-27, so the shipped file has
# no such entry; the rule itself stays covered here.
MANDONEL_RANK = UnlinkedRecord(
    de_external_id=MANDONEL.unique_name,
    max_rank=30,
    reason="The Wiki entry has no InternalName.",
    evidence="https://wiki.warframe.com/w/Mandonel",
    wiki_page="https://wiki.warframe.com/w/Mandonel",
)


def candidate_with(de: DeRecord, *wiki: WikiRecord):
    de_records, wiki_records = load_records(FIXTURES)
    overrides = dataclasses.replace(
        load_overrides(OVERRIDES_PATH), unlinked_de_records=(MANDONEL_RANK,)
    )
    return build_catalog_candidate(
        [*de_records, de],
        [*wiki_records, *wiki],
        overrides,
        load_source_metadata(FIXTURES),
        generated_at=GENERATED_AT,
    )


def test_record_the_wiki_does_not_identify_uses_its_reviewed_rank() -> None:
    items = candidate_with(MANDONEL).snapshot.items
    mandonel = next(item for item in items if item.name == "Mandonel")
    assert (mandonel.category, mandonel.subcategory) == ("archwing_weapon", "archgun")
    assert mandonel.is_mastery_counted
    assert mandonel.mastery_requirement == 10
    assert mandonel.mastery_policy == MasteryPolicy(
        MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
    )
    assert mandonel.wiki_page == "https://wiki.warframe.com/w/Mandonel"
    # Only the rank is reviewed; the rest comes from the DE record.
    assert {key: ref.source for key, ref in mandonel.provenance.items()} == {
        "name": "de",
        "category": "de",
        "mastery_requirement": "de",
        "mastery_policy": "reviewed",
    }


def test_game_color_markers_are_removed_from_descriptions() -> None:
    marked = dataclasses.replace(
        MANDONEL, description="Fires <DT_RADIATION_COLOR>Radiation projectiles."
    )
    items = candidate_with(marked).snapshot.items
    mandonel = next(item for item in items if item.name == "Mandonel")
    assert mandonel.description == "Fires Radiation projectiles."


def test_wiki_entry_for_an_unlinked_record_blocks_the_build() -> None:
    """The reviewed entry must go once the Wiki identifies the item."""
    wiki = WikiRecord(
        internal_name=MANDONEL.unique_name,
        name="Mandonel",
        link="Mandonel",
        family="Mandonel",
        class_="Archgun",
        slot="Archgun",
        type=None,
        mastery=10,
        max_rank=30,
    )
    with pytest.raises(RecordNormalizationError, match="unlinked_de_records"):
        candidate_with(MANDONEL, wiki)


def test_reviewed_rank_that_contradicts_the_source_blocks_the_build() -> None:
    changed = dataclasses.replace(MANDONEL, max_level_cap=40)
    with pytest.raises(RecordNormalizationError, match="maxLevelCap 40"):
        candidate_with(changed)


def test_duplicate_de_records_raise_their_conflicts(tmp_path: Path) -> None:
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    skana = cached.de_records[0]
    conflicting = dataclasses.replace(skana, name="Skana Prime")
    with pytest.raises(DuplicateDeRecordsError) as info:
        build_catalog_candidate(
            [skana, conflicting],
            cached.wiki_records,
            load_overrides(OVERRIDES_PATH),
            cached.sources,
        )
    assert info.value.conflicts == ((skana, conflicting),)


def test_record_normalization_failure_names_the_record(tmp_path: Path) -> None:
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    broken = dataclasses.replace(cached.de_records[0], max_level_cap=40)
    with pytest.raises(RecordNormalizationError) as info:
        build_catalog_candidate(
            [broken, cached.de_records[1]],
            cached.wiki_records,
            load_overrides(OVERRIDES_PATH),
            cached.sources,
        )
    assert info.value.de_unique_name == broken.unique_name
    assert isinstance(info.value.__cause__, ConflictingSourceValues)


def test_normalization_failure_precedes_the_unclassified_check(
    tmp_path: Path,
) -> None:
    """A broken record aborts before uncovered records are listed."""
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    broken = dataclasses.replace(cached.de_records[0], max_level_cap=40)
    with pytest.raises(RecordNormalizationError) as info:
        build_catalog_candidate(
            [broken, cached.de_records[1], mystery_record()],
            cached.wiki_records,
            load_overrides(OVERRIDES_PATH),
            cached.sources,
        )
    assert info.value.de_unique_name == broken.unique_name


def test_unclassified_records_raise_their_entries(tmp_path: Path) -> None:
    overrides = load_overrides(OVERRIDES_PATH)
    cached = load_cached_records(sample_cache(tmp_path / "cache"))
    with pytest.raises(UnclassifiedRecordsError) as info:
        build_catalog_candidate(
            [], cached.wiki_records, overrides, cached.sources
        )
    assert info.value.entries == (
        "wiki-only 'Skana' (/Lotus/Weapons/Tenno/Melee/LongSword/LongSword)",
        "wiki-only 'Braton' (/Lotus/Weapons/Tenno/Rifle/Rifle)",
    )
    with pytest.raises(UnclassifiedRecordsError) as info:
        build_catalog_candidate(
            [mystery_record()], [], overrides, load_source_metadata(FIXTURES)
        )
    assert info.value.entries == ("Mystery (/Lotus/Mystery/Item)",)


def test_snapshot_validation_failure_raises_its_violations() -> None:
    de_records, wiki_records = load_records(FIXTURES)
    with pytest.raises(SnapshotValidationError) as info:
        build_catalog_candidate(
            de_records,
            wiki_records,
            load_overrides(OVERRIDES_PATH),
            load_source_metadata(FIXTURES),
            generated_at="not-a-timestamp",
        )
    assert [violation.rule for violation in info.value.violations] == [
        SnapshotRule.TIMESTAMP
    ]
