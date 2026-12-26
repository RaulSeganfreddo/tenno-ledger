"""GUI tests for the side panel: editing, validation, and saving."""

import sqlite3

import pytest
from PySide6 import QtGui
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QTextDocument, QWheelEvent
from PySide6.QtWidgets import QApplication

from tenno_ledger.db import (
    get_catalog_overview,
    get_progress,
    list_progress,
    upsert_progress,
)
from tenno_ledger.models import UserItemProgress
from tenno_ledger.ui import catalog as catalog_module
from tenno_ledger.ui import item_panel as item_panel_module
from tenno_ledger.ui.catalog import COL_NAME, CatalogPage
from tenno_ledger.ui.widgets import literal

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
def page(qtbot, conn) -> CatalogPage:
    install_sample_catalog(conn)
    seed_progress(conn)
    add_unresolved(conn)
    page = CatalogPage(conn)
    qtbot.addWidget(page)
    return page


def open_item(page: CatalogPage, item_id: str):
    page.reveal(item_id)
    assert page.selected_item_ids() == [item_id]
    return page._panel


def test_panel_shows_stored_values_without_writing(page, conn) -> None:
    before = list_progress(conn)
    panel = open_item(page, ITEM_ALPHA)
    assert panel._title.text() == "Alpha"
    assert panel._title.toolTip() == literal(ITEM_ALPHA)
    assert (panel._rank.value(), panel._rank.maximum()) == (30, 30)
    assert panel._owned.isChecked() and panel._crafted.isChecked()
    assert panel._gilded.isHidden() is True
    assert panel._master_button.text() == "Mastered"
    assert panel._master_button.isEnabled() is False
    for item_id in (ITEM_BRAVO, ITEM_GAMMA, ITEM_DELTA, ITEM_EPSILON, GHOST):
        open_item(page, item_id)
    assert list_progress(conn) == before


def test_every_edit_is_saved_at_once(page, conn) -> None:
    panel = open_item(page, ITEM_ALPHA)
    panel._rank.setValue(12)
    assert get_progress(conn, ITEM_ALPHA).highest_credited_rank == 12
    panel._owned.setChecked(False)
    panel._priority.setValue(3)
    panel._forma.setValue(2)
    progress = get_progress(conn, ITEM_ALPHA)
    assert progress.owned is False
    assert progress.crafted is True
    assert (progress.priority, progress.forma_count) == (3, 2)
    assert panel._mastery.text() == "1,200 of 3,000 Mastery"


def test_notes_are_saved_after_a_pause_and_before_leaving(qtbot, page, conn) -> None:
    panel = open_item(page, ITEM_BRAVO)
    panel._notes.setPlainText("  forma later  ")
    assert get_progress(conn, ITEM_BRAVO).notes is None
    qtbot.waitUntil(
        lambda: get_progress(conn, ITEM_BRAVO).notes == "forma later", timeout=3000
    )
    # Saving must not rewrite what is being typed.
    assert panel._notes.toPlainText() == "  forma later  "

    panel._notes.setPlainText("second thought")
    open_item(page, ITEM_ALPHA)
    assert get_progress(conn, ITEM_BRAVO).notes == "second thought"
    assert get_progress(conn, ITEM_ALPHA).notes is None


def test_stepping_a_rank_is_one_undo_step(page, conn) -> None:
    panel = open_item(page, ITEM_BRAVO)
    for rank in (11, 12, 13):
        panel._rank.setValue(rank)
    panel._owned.setChecked(True)
    assert page._editor.undo() == "Bravo edited"
    progress = get_progress(conn, ITEM_BRAVO)
    assert (progress.owned, progress.highest_credited_rank) == (False, 13)
    page._editor.undo()
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 10
    assert panel._rank.value() == 10


def test_gilding_is_explained_and_nothing_is_saved(page, conn) -> None:
    panel = open_item(page, ITEM_EPSILON)
    assert panel._gilded.isHidden() is False
    panel._rank.setValue(5)
    assert panel._error.isHidden() is False
    assert "Tick Gilded first" in panel._error.text()
    assert get_progress(conn, ITEM_EPSILON) is None
    # The form never shows a value that is not saved.
    assert panel._rank.value() == 0
    panel._gilded.setChecked(True)
    assert panel._error.isHidden() is True
    panel._rank.setValue(5)
    progress = get_progress(conn, ITEM_EPSILON)
    assert (progress.highest_credited_rank, progress.gilded) == (5, True)
    assert panel._error.isHidden() is True


def test_missing_forma_is_explained(page, conn) -> None:
    panel = open_item(page, ITEM_GAMMA)
    panel._forma.setValue(2)
    assert panel._error.text() == "Not saved: rank 40 needs at least 5 Forma."
    assert panel._forma.value() == 5
    assert get_progress(conn, ITEM_GAMMA).forma_count == 5


def test_unresolved_item_is_editable_but_not_checked(page, conn) -> None:
    panel = open_item(page, GHOST)
    assert "cannot be checked" in panel._warning.text()
    assert panel._rank.maximum() == 99
    assert panel._master_button.isHidden() is True
    panel._rank.setValue(33)
    assert get_progress(conn, GHOST).highest_credited_rank == 33


def test_uncounted_item_has_no_editable_rank(page, conn) -> None:
    panel = open_item(page, ITEM_DELTA)
    assert panel._warning.text() == "This item gives no Mastery."
    assert panel._rank.isEnabled() is False
    assert panel._forma.isEnabled() is False
    panel._owned.setChecked(True)
    progress = get_progress(conn, ITEM_DELTA)
    assert (progress.owned, progress.highest_credited_rank) == (True, 0)


def test_values_the_form_cannot_show_are_never_overwritten(page, conn) -> None:
    """Editing one field leaves out-of-range restored values alone."""
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_BRAVO,
            highest_credited_rank=10,
            priority=250,
            forma_count=120,
            notes="  spaced  ",
        ),
    )
    page.refresh()
    panel = open_item(page, ITEM_BRAVO)
    assert panel._priority.value() == 99
    panel._owned.setChecked(True)
    progress = get_progress(conn, ITEM_BRAVO)
    assert progress.owned is True
    assert (progress.priority, progress.forma_count) == (250, 120)
    assert progress.notes == "  spaced  "


def test_invalid_restored_row_still_accepts_unrelated_edits(page, conn) -> None:
    upsert_progress(
        conn, UserItemProgress(item_id=ITEM_EPSILON, highest_credited_rank=20)
    )
    page.refresh()
    panel = open_item(page, ITEM_EPSILON)
    panel._owned.setChecked(True)
    assert get_progress(conn, ITEM_EPSILON).owned is True
    assert panel._error.isHidden() is True
    panel._rank.setValue(21)
    assert "Tick Gilded first" in panel._error.text()
    assert get_progress(conn, ITEM_EPSILON).highest_credited_rank == 20


def test_mark_mastered_button_saves_a_pending_note(qtbot, page, conn) -> None:
    panel = open_item(page, ITEM_BRAVO)
    panel._notes.setPlainText("almost there")
    qtbot.mouseClick(panel._master_button, Qt.MouseButton.LeftButton)
    progress = get_progress(conn, ITEM_BRAVO)
    assert (progress.highest_credited_rank, progress.notes) == (30, "almost there")
    assert get_catalog_overview(conn, ITEM_BRAVO).mastered is True


def test_catalog_text_is_never_parsed_as_markup(page) -> None:
    panel = open_item(page, ITEM_ALPHA)
    for label in (panel._title, panel._description, panel._error, panel._warning):
        assert label.textFormat() == Qt.TextFormat.PlainText


def turn_wheel(widget, notches: int) -> None:
    center = QPointF(widget.rect().center())
    event = QWheelEvent(
        center,
        QPointF(widget.mapToGlobal(widget.rect().center())),
        QPoint(),
        QPoint(0, 120 * notches),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


@pytest.mark.parametrize("focused", [False, True])
def test_the_mouse_wheel_never_changes_a_number(qtbot, page, conn, focused) -> None:
    before = list_progress(conn)
    panel = open_item(page, ITEM_ALPHA)
    page.show()
    for field in (panel._rank, panel._forma, panel._priority):
        if focused:
            field.setFocus()
        for notches in (-3, 3):
            turn_wheel(field, notches)
    assert panel._rank.value() == 30
    assert list_progress(conn) == before


def test_a_refused_rank_does_not_hold_back_other_edits(qtbot, page, conn) -> None:
    """A refused value used to block every later edit, losing the note."""
    panel = open_item(page, ITEM_EPSILON)
    panel._rank.setValue(10)
    panel._notes.setPlainText("remember this")
    open_item(page, ITEM_ALPHA)
    progress = get_progress(conn, ITEM_EPSILON)
    assert (progress.notes, progress.highest_credited_rank) == ("remember this", 0)

    open_item(page, ITEM_EPSILON)
    panel._rank.setValue(10)
    assert panel._error.isHidden() is False
    panel._owned.setChecked(True)
    assert get_progress(conn, ITEM_EPSILON).owned is True


def test_a_refused_rank_and_a_note_in_one_save(page, conn) -> None:
    panel = open_item(page, ITEM_EPSILON)
    panel._notes.setPlainText("typed first")
    panel._rank.setValue(10)  # saves both, before the note's own delay
    assert get_progress(conn, ITEM_EPSILON).notes == "typed first"
    assert get_progress(conn, ITEM_EPSILON).highest_credited_rank == 0
    assert "Tick Gilded first" in panel._error.text()
    assert panel._error.isHidden() is False


def test_mark_as_mastered_clears_an_outdated_explanation(page, conn) -> None:
    panel = open_item(page, ITEM_EPSILON)
    panel._rank.setValue(10)
    assert panel._error.isHidden() is False
    page.mark_selected_mastered()
    assert get_progress(conn, ITEM_EPSILON).highest_credited_rank == 30
    assert panel._error.isHidden() is True


def test_a_number_still_being_typed_is_saved_to_its_own_item(
    qtbot, page, conn
) -> None:
    panel = open_item(page, ITEM_BRAVO)
    panel._rank.lineEdit().setText("22 / 30")
    panel._rank.lineEdit().textEdited.emit("22 / 30")
    page.select_items([ITEM_ALPHA])
    assert get_progress(conn, ITEM_BRAVO).highest_credited_rank == 22
    assert get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30


def test_numbers_beyond_32_bits_do_not_mix_up_two_items(page, conn) -> None:
    """Such a value once left the previous item's note in the form."""
    conn.execute(
        "UPDATE user_item_progress SET notes = 'alpha note', priority = 7 "
        "WHERE item_id = ?",
        (ITEM_ALPHA,),
    )
    conn.execute(
        "UPDATE user_item_progress SET notes = 'bravo note', forma_count = ?, "
        "priority = ? WHERE item_id = ?",
        (2**31, -(2**40), ITEM_BRAVO),
    )
    page.refresh()
    open_item(page, ITEM_ALPHA)
    panel = open_item(page, ITEM_BRAVO)
    assert panel._notes.toPlainText() == "bravo note"
    assert (panel._forma.value(), panel._priority.value()) == (99, 0)
    panel._notes.setPlainText("bravo note, longer")
    panel.flush()
    bravo = get_progress(conn, ITEM_BRAVO)
    assert bravo.notes == "bravo note, longer"
    assert (bravo.forma_count, bravo.priority) == (2**31, -(2**40))
    assert get_progress(conn, ITEM_ALPHA).notes == "alpha note"


def test_a_half_filled_form_is_never_saved(page, conn, monkeypatch) -> None:
    panel = open_item(page, ITEM_ALPHA)
    before = list_progress(conn)

    def fail(_value) -> None:
        raise OverflowError("broken field")

    with monkeypatch.context() as patch:
        patch.setattr(panel._forma, "show_value", fail)
        with pytest.raises(OverflowError):
            panel._show_item(get_catalog_overview(conn, ITEM_BRAVO))
    panel._notes.setPlainText("belongs to nobody")
    panel.flush()
    assert list_progress(conn) == before


def test_an_edit_that_cannot_be_saved_is_reported_when_leaving(
    qtbot, page, conn, monkeypatch
) -> None:
    reported: list[tuple] = []
    monkeypatch.setattr(
        catalog_module.QMessageBox, "critical", lambda *args: reported.append(args)
    )
    panel = open_item(page, ITEM_BRAVO)
    conn.execute(
        "CREATE TRIGGER block BEFORE UPDATE ON user_item_progress "
        "BEGIN SELECT RAISE(ABORT, 'blocked by test trigger'); END"
    )
    panel._notes.setPlainText("cannot be stored")
    page.select_items([ITEM_ALPHA])
    qtbot.waitUntil(lambda: len(reported) == 1)
    assert "Bravo" in reported[0][2]
    assert "blocked by test trigger" in reported[0][2]
    page.select_items([ITEM_GAMMA])
    QApplication.processEvents()
    assert len(reported) == 1


def test_names_with_markup_stay_text_in_tooltips(qtbot, page, conn) -> None:
    name = "<img src=/etc/hostname><b>Bold</b> & co"
    conn.execute(
        "UPDATE user_item_progress SET last_known_name = ? WHERE item_id = ?",
        (name, GHOST),
    )
    page.refresh()
    open_item(page, GHOST)
    index = page._model.index(page._model.number_of(GHOST), COL_NAME)
    tooltip = index.data(Qt.ItemDataRole.ToolTipRole)
    assert "<img" not in tooltip and "<b>" not in tooltip
    # Qt must see markup here, or it would show the escapes themselves.
    assert QtGui.Qt.mightBeRichText(tooltip)
    document = QTextDocument()
    document.setHtml(tooltip)
    assert document.toPlainText() == name


@pytest.fixture
def broken_writes(conn):
    """Make every write to personal progress fail until dropped."""
    for number, action in enumerate(("INSERT", "UPDATE")):
        conn.execute(
            f"CREATE TRIGGER broken_{number} BEFORE {action} ON user_item_progress "
            "BEGIN SELECT RAISE(ABORT, 'blocked by test trigger'); END"
        )

    def repair() -> None:
        conn.execute("DROP TRIGGER broken_0")
        conn.execute("DROP TRIGGER broken_1")

    return repair


@pytest.mark.parametrize(
    "redraw",
    [
        lambda page: page.refresh(),
        lambda page: page._search.setText("bra"),
        lambda page: page._sort.setCurrentIndex(page._sort.findData("closest")),
        lambda page: page.set_view("list"),
        lambda page: page.set_group("warframes", "Warframes"),
    ],
)
def test_an_edit_that_failed_survives_a_redraw_and_is_tried_again(
    page, conn, broken_writes, redraw
) -> None:
    panel = open_item(page, ITEM_BRAVO)
    panel._notes.setPlainText("do not lose me")
    panel._rank.setValue(12)
    panel.flush()
    assert "blocked by test trigger" in panel._error.text()
    redraw(page)
    assert panel._notes.toPlainText() == "do not lose me"
    assert panel._rank.value() == 12
    assert panel._error.isHidden() is False
    assert "do not lose me" in panel.unsaved()

    broken_writes()
    panel.flush()
    progress = get_progress(conn, ITEM_BRAVO)
    assert (progress.notes, progress.highest_credited_rank) == ("do not lose me", 12)
    assert panel.unsaved() == ""
    assert panel._error.isHidden() is True


def test_a_failed_note_is_repeated_in_the_message_after_reveal(
    qtbot, page, monkeypatch, broken_writes
) -> None:
    reported: list[tuple] = []
    monkeypatch.setattr(
        catalog_module.QMessageBox, "critical", lambda *args: reported.append(args)
    )
    panel = open_item(page, ITEM_BRAVO)
    panel._notes.setPlainText("do not lose me")
    page.reveal(ITEM_DELTA)  # clears filters first, which redraws Bravo
    qtbot.waitUntil(lambda: len(reported) == 1)
    assert "Bravo" in reported[0][2] and "do not lose me" in reported[0][2]


def test_a_refusal_is_explained_after_moving_on(qtbot, page) -> None:
    panel = open_item(page, ITEM_EPSILON)
    panel._rank.setValue(10)
    with qtbot.waitSignal(page.notice) as signal:
        page.select_items([ITEM_ALPHA])
    assert signal.args[0].startswith("Epsilon: Not saved")
    with qtbot.assertNotEmitted(page.notice):
        page.select_items([ITEM_BRAVO])


def test_an_unreadable_database_is_reported(page, monkeypatch) -> None:
    panel = open_item(page, ITEM_BRAVO)

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(item_panel_module.database, "get_progress", locked)
    panel._owned.setChecked(True)
    assert panel._error.text() == "Not saved: database is locked"


def test_an_invalid_stored_row_says_how_to_repair_it(page, conn) -> None:
    conn.execute(
        "UPDATE user_item_progress SET forma_count = 0 WHERE item_id = ?",
        (ITEM_GAMMA,),
    )
    page.refresh()
    panel = open_item(page, ITEM_GAMMA)
    panel._forma.setValue(1)
    assert "type the final number" in panel._error.text()
    panel._forma.setValue(5)
    assert get_progress(conn, ITEM_GAMMA).forma_count == 5
    assert panel._error.isHidden() is True


@pytest.mark.parametrize(
    "redraw", [lambda page: page.refresh(), lambda page: page.set_view("list")]
)
def test_a_redraw_shows_what_it_just_saved(page, conn, redraw) -> None:
    """Rows read before the pending edit was saved used to be shown after it."""
    panel = open_item(page, ITEM_BRAVO)
    panel._notes.setPlainText("typed just now")
    panel._rank.lineEdit().setText("22 / 30")
    panel._rank.lineEdit().textEdited.emit("22 / 30")
    redraw(page)
    progress = get_progress(conn, ITEM_BRAVO)
    assert (progress.highest_credited_rank, progress.notes) == (22, "typed just now")
    assert panel._rank.value() == 22
    assert panel._notes.toPlainText() == "typed just now"
    assert panel._mastery.text() == "4,400 of 6,000 Mastery"
