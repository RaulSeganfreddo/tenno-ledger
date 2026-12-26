"""Readable groups and progress summaries over overview rows."""

from dataclasses import replace

import pytest

from tenno_ledger import groups
from tenno_ledger.db import catalog_overview, get_catalog_overview, mastery_totals
from tenno_ledger.groups import (
    ItemState,
    closest_to_mastered,
    group_of,
    group_progress,
    item_state,
    ranks_left,
)
from tenno_ledger.services.catalog import install_bundled_catalog

from catalog_helpers import needs_built_catalog
from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    add_unresolved,
    install_sample_catalog,
    seed_progress,
)


@pytest.fixture
def seeded(conn):
    install_sample_catalog(conn)
    seed_progress(conn)
    return conn


@needs_built_catalog
def test_every_bundled_item_has_a_named_group(conn) -> None:
    """A new catalog category must get a label, not end up in Other."""
    install_bundled_catalog(conn)
    rows = [row for row in catalog_overview(conn) if row.is_mastery_counted]
    assert {row.name for row in rows if group_of(row) is groups.OTHER} == set()
    progress = group_progress(rows)
    assert sum(entry.total for entry in progress) == mastery_totals(conn).tracked_items
    # Ability weapons are the only group without counted items.
    assert [entry.group for entry in progress] == [
        group for group in groups.GROUPS if group.key != "exalted"
    ]
    uncounted = [row for row in catalog_overview(conn) if not row.is_mastery_counted]
    assert {group_of(row).key for row in uncounted} == {"exalted", "melee"}


def test_group_uses_the_subcategory_when_it_is_known(seeded) -> None:
    row = get_catalog_overview(seeded, ITEM_ALPHA)
    assert group_of(replace(row, category="weapon", subcategory="melee")).key == "melee"
    assert group_of(replace(row, category="modular", subcategory="zaw")).key == "modular"
    assert group_of(replace(row, category="weapon", subcategory="new")) is groups.OTHER


def test_states(seeded) -> None:
    add_unresolved(seeded)
    states = {row.item_id: item_state(row) for row in catalog_overview(seeded)}
    assert states[ITEM_ALPHA] is ItemState.MASTERED
    assert states[ITEM_BRAVO] is ItemState.IN_PROGRESS
    assert states[ITEM_EPSILON] is ItemState.NOT_STARTED
    assert states[ITEM_DELTA] is None
    assert states[GHOST] is None


def test_group_progress_ignores_what_is_not_tracked(seeded) -> None:
    add_unresolved(seeded)
    rows = catalog_overview(seeded)
    rows = [replace(r, ignored=True) if r.item_id == ITEM_BRAVO else r for r in rows]
    assert [entry.group.key for entry in group_progress(rows)] == ["modular", "other"]
    kept = group_progress(rows, keep="warframes")
    assert [(entry.group.key, entry.total) for entry in kept] == [
        ("warframes", 0),
        ("modular", 1),
        ("other", 2),
    ]
    assert closest_to_mastered(rows, 5) == []


def test_closest_items_come_first(seeded) -> None:
    bravo = get_catalog_overview(seeded, ITEM_BRAVO)
    rows = [
        replace(bravo, item_id="a", name="Far", highest_credited_rank=3),
        replace(bravo, item_id="b", name="near", highest_credited_rank=29),
        replace(bravo, item_id="c", name="Also near", highest_credited_rank=29),
    ]
    assert [row.name for row in closest_to_mastered(rows, 2)] == ["Also near", "near"]
    assert ranks_left(rows[0]) == 27
