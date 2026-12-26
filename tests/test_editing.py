"""The undo history and the database operations behind it."""

import sqlite3
from dataclasses import replace

import pytest

from tenno_ledger import db as database
from tenno_ledger.db import catalog_overview, get_catalog_overview, get_progress
from tenno_ledger.mastery import progress_violations
from tenno_ledger.ui import editing
from tenno_ledger.ui.editing import MAX_STEPS, ProgressEditor

from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_DELTA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    add_unresolved,
    install_sample_catalog,
    seed_progress,
)


@pytest.fixture
def seeded(conn):
    install_sample_catalog(conn)
    seed_progress(conn)
    add_unresolved(conn)
    return conn


def stored(conn) -> list[tuple]:
    return [
        tuple(row)
        for row in conn.execute("SELECT * FROM user_item_progress ORDER BY item_id")
    ]


def set_owned(editor, conn, item_id, owned, **options) -> bool:
    row = get_catalog_overview(conn, item_id)
    return editor.apply(
        f"{item_id} {owned}",
        [item_id],
        lambda: database.set_owned_for_items(conn, [row], owned),
        **options,
    )


def test_marking_everything_mastered_respects_the_rules(seeded) -> None:
    rows = catalog_overview(seeded)
    assert database.mark_items_mastered(seeded, rows) == 2
    for row in catalog_overview(seeded):
        policy = database.overview_policy(row)
        if row.item_id in (ITEM_DELTA, GHOST):
            continue
        assert row.mastered is True
        assert (
            progress_violations(
                policy,
                highest_credited_rank=row.highest_credited_rank,
                gilded=row.gilded,
                forma_count=row.forma_count,
            )
            == ()
        )
    # No Mastery, or no known maximum: nothing to raise.
    assert get_progress(seeded, ITEM_DELTA) is None
    assert get_progress(seeded, GHOST).highest_credited_rank == 40


def test_marking_a_rank_40_item_adds_the_forma_it_needs(seeded) -> None:
    seeded.execute("DELETE FROM user_item_progress WHERE item_id = ?", (ITEM_GAMMA,))
    row = get_catalog_overview(seeded, ITEM_GAMMA)
    assert database.mark_items_mastered(seeded, [row]) == 1
    progress = get_progress(seeded, ITEM_GAMMA)
    assert (progress.highest_credited_rank, progress.forma_count) == (40, 5)


def test_marking_mastered_is_atomic(seeded) -> None:
    before = stored(seeded)
    seeded.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_item_progress "
        f"WHEN NEW.item_id = '{ITEM_EPSILON}' "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    rows = [
        get_catalog_overview(seeded, ITEM_BRAVO),
        get_catalog_overview(seeded, ITEM_EPSILON),
    ]
    with pytest.raises(sqlite3.IntegrityError):
        database.mark_items_mastered(seeded, rows)
    assert stored(seeded) == before
    assert seeded.in_transaction is False


def test_undo_restores_rows_byte_for_byte(seeded) -> None:
    before = stored(seeded)
    catalog = [tuple(r) for r in seeded.execute("SELECT * FROM catalog_items")]
    editor = ProgressEditor(seeded)
    rows = catalog_overview(seeded)
    ids = [row.item_id for row in rows]
    editor.apply("mastered", ids, lambda: database.mark_items_mastered(seeded, rows))
    editor.apply(
        "ignored", ids, lambda: database.set_ignored_for_items(seeded, rows, True)
    )
    assert stored(seeded) != before
    assert editor.undo() == "ignored"
    assert editor.undo() == "mastered"
    assert editor.undo() is None
    assert stored(seeded) == before
    assert [tuple(r) for r in seeded.execute("SELECT * FROM catalog_items")] == catalog


def test_an_edit_that_changes_nothing_is_not_recorded(qtbot, seeded) -> None:
    editor = ProgressEditor(seeded)
    with qtbot.assertNotEmitted(editor.changed):
        assert set_owned(editor, seeded, ITEM_ALPHA, True) is False
    assert editor.undo() is None


def test_a_failed_edit_is_not_recorded(seeded) -> None:
    editor = ProgressEditor(seeded)

    def fail() -> None:
        raise database.DatabaseError("no")

    with pytest.raises(database.DatabaseError):
        editor.apply("broken", [ITEM_ALPHA], fail)
    assert editor.undo() is None


def test_undo_never_discards_a_change_made_elsewhere(seeded) -> None:
    editor = ProgressEditor(seeded)
    set_owned(editor, seeded, ITEM_BRAVO, True)
    seeded.execute(
        "UPDATE user_item_progress SET notes = 'elsewhere' WHERE item_id = ?",
        (ITEM_BRAVO,),
    )
    after = stored(seeded)
    assert editor.undo() is None
    assert stored(seeded) == after


def test_merging_joins_only_consecutive_edits_of_the_same_field(seeded) -> None:
    editor = ProgressEditor(seeded)
    row = get_catalog_overview(seeded, ITEM_BRAVO)
    set_owned(editor, seeded, ITEM_BRAVO, True, merge_key="x")
    editor.apply(
        "ignored",
        [ITEM_BRAVO],
        lambda: database.set_ignored_for_items(seeded, [row], True),
        merge_key="x",
    )
    set_owned(editor, seeded, ITEM_BRAVO, False, merge_key="y")
    assert editor.undo() == f"{ITEM_BRAVO} False"
    assert get_progress(seeded, ITEM_BRAVO).owned is True
    assert editor.undo() == "ignored"
    assert get_progress(seeded, ITEM_BRAVO).owned is False
    assert get_progress(seeded, ITEM_BRAVO).ignored is False
    assert editor.undo() is None


def test_history_is_bounded_and_can_be_cleared(seeded) -> None:
    editor = ProgressEditor(seeded)
    for number in range(MAX_STEPS + 5):
        set_owned(editor, seeded, ITEM_BRAVO, number % 2 == 0)
    assert len(editor._steps) == MAX_STEPS
    editor.clear()
    assert editor.undo() is None


def test_an_edit_without_effect_does_not_block_the_undo_before_it(
    seeded, monkeypatch
) -> None:
    editor = ProgressEditor(seeded)
    before = stored(seeded)
    row = get_catalog_overview(seeded, ITEM_BRAVO)
    editor.apply(
        "mastered", [ITEM_BRAVO], lambda: database.mark_items_mastered(seeded, [row])
    )
    monkeypatch.setattr(database, "utc_now", lambda: "2099-01-01T00:00:00Z")
    after = stored(seeded)
    assert set_owned(editor, seeded, ITEM_BRAVO, False) is False
    assert stored(seeded) == after  # not even the write time moved
    # The same holds for a write that only moves the time.
    seeded.execute(
        "UPDATE user_item_progress SET updated_at = '2099-01-01T00:00:00Z' "
        "WHERE item_id = ?",
        (ITEM_BRAVO,),
    )
    assert editor.undo() == "mastered"
    assert stored(seeded) == before


def test_edits_far_apart_or_after_an_undo_are_not_merged(
    seeded, monkeypatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(editing.time, "monotonic", lambda: clock[0])
    editor = ProgressEditor(seeded)

    def rank(value: int) -> None:
        row = get_catalog_overview(seeded, ITEM_BRAVO)
        progress = get_progress(seeded, ITEM_BRAVO)
        progress = replace(progress, highest_credited_rank=value)
        editor.apply(
            f"rank {value}",
            [ITEM_BRAVO],
            lambda: database.upsert_progress(
                seeded, progress, policy=database.overview_policy(row)
            ),
            merge_key="rank",
        )

    def current() -> int:
        return get_progress(seeded, ITEM_BRAVO).highest_credited_rank

    rank(11)
    rank(12)
    clock[0] += editing.MERGE_SECONDS + 1
    rank(15)
    editor.undo()
    assert current() == 12
    editor.undo()
    assert current() == 10

    rank(12)
    set_owned(editor, seeded, ITEM_BRAVO, True)
    editor.undo()
    rank(20)  # right after an undo: a new edit, not part of the older one
    editor.undo()
    assert current() == 12


def test_a_failed_undo_can_be_tried_again(seeded) -> None:
    editor = ProgressEditor(seeded)
    set_owned(editor, seeded, ITEM_BRAVO, True)
    after = stored(seeded)
    seeded.execute(
        "CREATE TRIGGER block BEFORE INSERT ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        editor.undo()
    assert stored(seeded) == after
    seeded.execute("DROP TRIGGER block")
    assert editor.undo() is not None
    assert get_progress(seeded, ITEM_BRAVO).owned is False


def test_stepping_back_to_the_start_leaves_nothing_to_undo(qtbot, seeded) -> None:
    editor = ProgressEditor(seeded)
    set_owned(editor, seeded, ITEM_ALPHA, False)
    set_owned(editor, seeded, ITEM_BRAVO, True, merge_key="x")
    with qtbot.waitSignal(editor.history_changed) as signal:
        set_owned(editor, seeded, ITEM_BRAVO, False, merge_key="x")
    assert signal.args == [f"{ITEM_ALPHA} False"]
    assert editor.undo() == f"{ITEM_ALPHA} False"
    assert editor.undo() is None
