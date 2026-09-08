"""GUI tests for the Item Details dialog."""

from tenno_ledger.db import get_progress
from tenno_ledger.ui.item_details import ItemDetailsDialog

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


def make_dialog(qtbot, conn, item_id: str) -> ItemDetailsDialog:
    dialog = ItemDetailsDialog(conn, item_id)
    qtbot.addWidget(dialog)
    return dialog


def test_dialog_loads_existing_values(qtbot, conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    dialog = make_dialog(qtbot, conn, ITEM_ALPHA)
    assert dialog._title_label.text() == "Alpha"
    assert dialog._id_label.text() == ITEM_ALPHA
    assert dialog._rank.value() == 30
    assert dialog._rank.maximum() == 30
    assert dialog._owned.isChecked() is True
    assert dialog._crafted.isChecked() is True
    assert dialog._gilded.isChecked() is False
    assert "100 Mastery per rank" in dialog._policy_label.text()
    assert dialog._warning_label.text() == ""


def test_save_writes_all_edited_fields(qtbot, conn) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    dialog = make_dialog(qtbot, conn, ITEM_ALPHA)
    dialog._rank.setValue(12)
    dialog._owned.setChecked(False)
    dialog._crafted.setChecked(False)
    dialog._priority.setValue(3)
    dialog._notes.setPlainText("forma later")
    dialog._save()
    progress = get_progress(conn, ITEM_ALPHA)
    assert progress.highest_credited_rank == 12
    assert progress.owned is False
    assert progress.priority == 3
    assert progress.notes == "forma later"
    assert progress.updated_at is not None
    assert dialog.result() == dialog.DialogCode.Accepted


def test_validation_error_is_shown_and_nothing_saved(qtbot, conn) -> None:
    install_sample_catalog(conn)
    dialog = make_dialog(qtbot, conn, ITEM_EPSILON)  # gilding-gated
    assert get_progress(conn, ITEM_EPSILON) is None
    dialog._rank.setValue(5)  # gilded stays unchecked
    dialog._save()
    assert dialog.result() != dialog.DialogCode.Accepted
    assert dialog._error_label.isHidden() is False
    assert "gilding" in dialog._error_label.text()
    assert get_progress(conn, ITEM_EPSILON) is None


def test_unresolved_item_marks_values_as_unvalidated(qtbot, conn) -> None:
    install_sample_catalog(conn)
    add_unresolved(conn)
    dialog = make_dialog(qtbot, conn, GHOST)
    assert "not in the current catalog" in dialog._warning_label.text()
    assert "cannot be validated" in dialog._warning_label.text()
    assert dialog._rank.maximum() == 99
    dialog._rank.setValue(33)
    dialog._save()
    progress = get_progress(conn, GHOST)
    assert progress.highest_credited_rank == 33
    assert dialog.result() == dialog.DialogCode.Accepted


def test_none_kind_item_has_no_editable_rank(qtbot, conn) -> None:
    install_sample_catalog(conn)
    dialog = make_dialog(qtbot, conn, ITEM_DELTA)
    assert "not counted for Mastery" in dialog._policy_label.text()
    assert dialog._rank.isEnabled() is False
    assert dialog._rank.value() == 0
    assert dialog._gilded.isEnabled() is False
    assert dialog._forma.isEnabled() is False
    dialog._save()
    progress = get_progress(conn, ITEM_DELTA)
    assert progress is not None
    assert progress.highest_credited_rank == 0


def test_ignored_flag_and_notes_round_trip(qtbot, conn) -> None:
    install_sample_catalog(conn)
    dialog = make_dialog(qtbot, conn, ITEM_BRAVO)
    dialog._ignored.setChecked(True)
    dialog._notes.setPlainText("   keep notes trimmed   ")
    dialog._save()
    progress = get_progress(conn, ITEM_BRAVO)
    assert progress.ignored is True
    assert progress.notes == "keep notes trimmed"
