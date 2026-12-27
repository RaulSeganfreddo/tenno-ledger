"""Marks made by hand: the database operation, totals, and the undo history."""

import sqlite3

import pytest

from tenno_ledger import db as database
from tenno_ledger.account import account_mastery
from tenno_ledger.db import ProgressValidationError, set_source_marks
from tenno_ledger.ui.editing import ProgressEditor

from source_helpers import (
    JUNCTION,
    NODE,
    PILOTING,
    RIDING,
    install_source_catalog,
    personal_rows,
    record_import,
    sample_sources,
    set_stored,
    stored_values,
)
from ui_helpers import ITEM_BRAVO, seed_progress


@pytest.fixture
def imported(conn):
    install_source_catalog(conn)
    record_import(conn)
    return conn


def overview(conn, source_id: str) -> database.SourceOverviewRow:
    return next(
        row for row in database.source_overview(conn) if row.source_id == source_id
    )


def retire(conn, source_id: str) -> None:
    conn.execute(
        "UPDATE mastery_sources SET is_active = 0 WHERE id = ?", (source_id,)
    )


# Stored values are (level, steel_path, marked_level, marked_steel_path).
@pytest.mark.parametrize(
    ("before", "edit", "after"),
    [
        (None, {"level": 1}, (0, 0, 1, 0)),
        (None, {"steel_path": True}, (0, 0, 1, 1)),
        (None, {"level": 0}, None),
        (None, {"steel_path": False}, None),
        ((0, 0, 1, 0), {"level": 0}, None),
        ((0, 0, 1, 0), {"level": 1}, (0, 0, 1, 0)),
        ((0, 0, 1, 0), {"steel_path": True}, (0, 0, 1, 1)),
        ((0, 0, 1, 1), {"level": 0}, None),
        ((0, 0, 1, 1), {"steel_path": False}, (0, 0, 1, 0)),
        ((1, 0, 0, 0), {"steel_path": True}, (1, 0, 0, 1)),
        ((1, 0, 0, 0), {"level": 1}, (1, 0, 0, 0)),
        ((1, 0, 0, 1), {"steel_path": False}, (1, 0, 0, 0)),
        ((1, 1, 0, 0), {"steel_path": True}, (1, 1, 0, 0)),
        ((1, 1, 0, 0), {"level": 1}, (1, 1, 0, 0)),
    ],
)
def test_node_transitions(imported, before, edit, after) -> None:
    if before is not None:
        set_stored(imported, NODE, *before)
    changed = set_source_marks(imported, NODE, **edit)
    assert changed is (before != after)
    assert stored_values(imported).get(NODE) == after
    assert imported.in_transaction is False


@pytest.mark.parametrize(
    ("before", "edit", "after"),
    [
        (None, {"level": 3}, (0, 0, 3, 0)),
        (None, {"level": 10}, (0, 0, 10, 0)),
        ((0, 0, 3, 0), {"level": 7}, (0, 0, 7, 0)),
        ((0, 0, 7, 0), {"level": 2}, (0, 0, 2, 0)),
        ((0, 0, 3, 0), {"level": 0}, None),
        ((4, 0, 0, 0), {"level": 6}, (4, 0, 6, 0)),
        ((4, 0, 6, 0), {"level": 5}, (4, 0, 5, 0)),
        ((4, 0, 6, 0), {"level": 4}, (4, 0, 0, 0)),
        ((4, 0, 0, 0), {"level": 4}, (4, 0, 0, 0)),
    ],
)
def test_intrinsic_transitions(imported, before, edit, after) -> None:
    if before is not None:
        set_stored(imported, PILOTING, *before)
    set_source_marks(imported, PILOTING, **edit)
    assert stored_values(imported).get(PILOTING) == after


@pytest.mark.parametrize(
    ("source_id", "before", "edit", "message"),
    [
        (NODE, (1, 0, 0, 0), {"level": 0}, "confirmed cannot be lowered"),
        (NODE, (1, 0, 0, 1), {"level": 0}, "confirmed cannot be lowered"),
        (NODE, (1, 1, 0, 0), {"level": 0}, "confirmed cannot be lowered"),
        (NODE, (1, 1, 0, 0), {"steel_path": False}, "confirmed cannot be lowered"),
        (PILOTING, (4, 0, 6, 0), {"level": 3}, "confirmed cannot be lowered"),
        (NODE, None, {"level": 2}, "level_out_of_range"),
        (NODE, None, {"level": -1}, "level_out_of_range"),
        (NODE, None, {"level": 0, "steel_path": True}, "steel_path"),
        (NODE, (0, 0, 1, 1), {"level": 0, "steel_path": True}, "steel_path"),
        (PILOTING, None, {"level": 11}, "level_out_of_range"),
        (PILOTING, None, {"steel_path": True}, "no Steel Path"),
        ("de:Unknown", None, {"level": 1}, "not in the catalog"),
    ],
)
def test_refused_marks_change_nothing(
    imported, source_id, before, edit, message
) -> None:
    if before is not None:
        set_stored(imported, source_id, *before)
    rows = personal_rows(imported)
    with pytest.raises(ProgressValidationError, match=message):
        set_source_marks(imported, source_id, **edit)
    assert personal_rows(imported) == rows
    assert imported.in_transaction is False


def test_marks_need_an_import(conn) -> None:
    install_source_catalog(conn)
    with pytest.raises(ProgressValidationError, match="import first"):
        set_source_marks(conn, NODE, level=1)
    assert stored_values(conn) == {}


def test_a_mark_keeps_identity_hints(imported) -> None:
    set_source_marks(imported, NODE, level=1)
    row = imported.execute("SELECT * FROM user_source_progress").fetchone()
    assert (row["last_known_name"], row["last_known_kind"]) == ("Gaia", "node")
    assert row["updated_at"].endswith("Z")


def test_an_odd_restored_value_does_not_block_marking(imported) -> None:
    set_stored(imported, NODE, 5, 0, 0, 0)
    assert set_source_marks(imported, NODE, steel_path=True)
    assert stored_values(imported)[NODE] == (5, 0, 0, 1)


def test_an_inactive_source_only_loses_marks(imported) -> None:
    set_stored(imported, NODE, 0, 0, 1, 1)
    set_stored(imported, PILOTING, 4, 0, 6, 0)
    retire(imported, NODE)
    retire(imported, PILOTING)
    retire(imported, JUNCTION)
    rows = personal_rows(imported)
    for source_id, edit in (
        (JUNCTION, {"level": 1}),
        (PILOTING, {"level": 8}),
        (PILOTING, {"level": 5}),
    ):
        with pytest.raises(ProgressValidationError, match="only be removed"):
            set_source_marks(imported, source_id, **edit)
    assert personal_rows(imported) == rows
    assert set_source_marks(imported, NODE, steel_path=False)
    assert set_source_marks(imported, NODE, level=0)
    assert set_source_marks(imported, PILOTING, level=4)
    assert stored_values(imported) == {PILOTING: (4, 0, 0, 0)}


def test_effective_values_stand_beside_confirmed_ones(imported) -> None:
    set_stored(imported, NODE, 1, 0, 0, 1)
    set_stored(imported, PILOTING, 4, 0, 6, 0)
    node, piloting = overview(imported, NODE), overview(imported, PILOTING)
    assert (node.level, node.steel_path) == (1, True)
    assert (node.confirmed_level, node.confirmed_steel_path) == (1, False)
    assert (node.level_marked, node.steel_path_marked) == (False, True)
    assert (node.earned_mastery, node.marked_mastery) == (48, 24)
    assert (piloting.level, piloting.confirmed_level) == (6, 4)
    assert (piloting.earned_mastery, piloting.marked_mastery) == (9_000, 3_000)
    assert database.credited_source_mastery(imported) == 24 + 6_000


def test_account_mastery_includes_and_counts_marks(imported) -> None:
    before = account_mastery(imported)
    assert (before.marked_mastery, before.marked_sources) == (0, 0)
    set_source_marks(imported, NODE, steel_path=True)
    set_source_marks(imported, RIDING, level=2)
    after = account_mastery(imported)
    assert after.total == before.total + 48 + 3_000
    assert (after.marked_mastery, after.marked_sources) == (3_048, 2)


def test_a_mark_on_an_unknown_source_makes_the_total_a_minimum(imported) -> None:
    set_stored(imported, "de:Gone", 0, 0, 1, 0)
    assert account_mastery(imported).uncounted == 1


def test_catalog_operations_leave_marks_unchanged(imported) -> None:
    set_source_marks(imported, NODE, steel_path=True)
    set_source_marks(imported, PILOTING, level=3)
    before = personal_rows(imported)
    install_source_catalog(
        imported, [source for source in sample_sources() if source.id != NODE]
    )
    assert personal_rows(imported) == before
    assert overview(imported, NODE).is_active is False
    install_source_catalog(imported)
    assert personal_rows(imported) == before


# --- undo -------------------------------------------------------------------


def mark(editor, conn, source_id: str, label: str, **edit) -> bool:
    return editor.apply_sources(
        label, [source_id], lambda: set_source_marks(conn, source_id, **edit)
    )


def own(editor, conn, owned: bool) -> bool:
    row = database.get_catalog_overview(conn, ITEM_BRAVO)
    return editor.apply(
        f"owned {owned}",
        [ITEM_BRAVO],
        lambda: database.set_owned_for_items(conn, [row], owned),
    )


def test_marks_and_equipment_share_one_history(qtbot, imported) -> None:
    seed_progress(imported)
    set_stored(imported, NODE, 1, 0, 0, 0)
    start = personal_rows(imported)
    editor = ProgressEditor(imported)
    mark(editor, imported, NODE, "steel", steel_path=True)
    after_steel = personal_rows(imported)
    own(editor, imported, True)
    with qtbot.waitSignal(editor.sources_changed) as signal:
        with qtbot.assertNotEmitted(editor.changed):
            mark(editor, imported, JUNCTION, "junction", level=1)
    assert signal.args == [[JUNCTION]]

    with qtbot.assertNotEmitted(editor.changed):
        assert editor.undo() == "junction"
    with qtbot.assertNotEmitted(editor.sources_changed):
        assert editor.undo() == "owned True"
    assert personal_rows(imported) == after_steel
    assert editor.undo() == "steel"
    assert personal_rows(imported) == start
    assert editor.undo() is None


def test_undo_brings_a_removed_mark_back_byte_for_byte(imported) -> None:
    set_stored(imported, NODE, 0, 0, 1, 1)
    before = personal_rows(imported)
    editor = ProgressEditor(imported)
    mark(editor, imported, NODE, "removed", level=0)
    assert stored_values(imported) == {}
    assert editor.undo() == "removed"
    assert personal_rows(imported) == before


def test_undo_never_discards_a_mark_changed_elsewhere(imported) -> None:
    editor = ProgressEditor(imported)
    mark(editor, imported, NODE, "marked", level=1)
    imported.execute("UPDATE user_source_progress SET level = 1, marked_level = 0")
    after = personal_rows(imported)
    assert editor.undo() is None
    assert personal_rows(imported) == after


def test_a_failed_undo_of_a_mark_can_be_tried_again(imported) -> None:
    editor = ProgressEditor(imported)
    mark(editor, imported, NODE, "marked", level=1)
    imported.execute(
        "CREATE TRIGGER block BEFORE DELETE ON user_source_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        editor.undo()
    assert stored_values(imported) == {NODE: (0, 0, 1, 0)}
    imported.execute("DROP TRIGGER block")
    assert editor.undo() == "marked"
    assert stored_values(imported) == {}


def test_stepping_a_rank_back_announces_nothing_older(qtbot, imported) -> None:
    editor = ProgressEditor(imported)
    mark(editor, imported, NODE, "marked", level=1)

    def rank(value: int) -> None:
        editor.apply_sources(
            f"rank {value}",
            [PILOTING],
            lambda: set_source_marks(imported, PILOTING, level=value),
            announce=True,
            merge_key="rank",
        )

    rank(1)
    rank(2)
    with qtbot.assertNotEmitted(editor.announced):
        rank(0)
    assert editor.undo() == "marked"
    assert editor.undo() is None
