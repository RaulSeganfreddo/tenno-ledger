"""GUI tests for the Warframe profile import flow."""

import json
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox

from tenno_ledger import db as database
from tenno_ledger.services.profile_import import (
    ParsedProfile,
    parse_profile,
    plan_import,
)
from tenno_ledger.ui import profile_import as import_ui
from tenno_ledger.ui.main_window import MainWindow
from tenno_ledger.ui.profile_import import (
    ProfileImportDialog,
    import_warframe_profile,
)
from tenno_ledger.ui.settings import SettingsPage

from source_helpers import (
    NODE,
    PILOTING,
    full_profile,
    install_source_catalog,
    make_source,
    mission,
    record_import,
    source_progress,
    stored_values,
)
from ui_helpers import (
    ITEM_ALPHA,
    ITEM_EPSILON,
    ITEM_GAMMA,
    install_sample_catalog,
    seed_progress,
)

HOSTILE = "<img src='file:///etc/passwd'><b>/Lotus/Unknown</b>"


@pytest.fixture
def messages(monkeypatch):
    shown: dict[str, list[str]] = {"information": [], "critical": []}
    for kind, texts in shown.items():
        monkeypatch.setattr(
            QMessageBox,
            kind,
            staticmethod(lambda parent, title, text, _texts=texts: _texts.append(text)),
        )
    return shown


def choose(monkeypatch, tmp_path, content: str, *, accept: bool = True) -> None:
    path = tmp_path / "profile.html"
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        import_ui.QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: (str(path), "")),
    )
    code = QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected
    monkeypatch.setattr(ProfileImportDialog, "exec", lambda self: code)


def saved_page(*entries: tuple[str, int]) -> str:
    rows = [{"ItemType": item_type, "XP": xp} for item_type, xp in entries]
    return f"<html><pre>{json.dumps({'XPInfo': rows})}</pre></html>"


def test_preview_shows_changes_and_untrusted_text_as_plain_text(qtbot, conn) -> None:
    install_sample_catalog(conn)
    plan = plan_import(
        conn,
        ParsedProfile({ITEM_GAMMA: 512_000, ITEM_EPSILON: 450_000, HOSTILE: 1}, 0),
    )
    dialog = ProfileImportDialog(plan)
    qtbot.addWidget(dialog)
    table = dialog._table
    assert [
        [table.item(row, column).text() for column in range(table.columnCount())]
        for row in range(table.rowCount())
    ] == [
        ["Epsilon", "modular", "0", "30 / 30", "gilded"],
        ["Gamma", "weapon", "0", "32 / 40", "at least 1 Forma"],
    ]
    assert "assumed to be gilded" in dialog._summary.text()
    assert dialog._not_imported.toPlainText() == HOSTILE
    for label in dialog.findChildren(QLabel):
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert HOSTILE not in label.text()
    assert dialog._import_button.isEnabled()


def test_preview_without_changes_cannot_be_accepted(qtbot, conn) -> None:
    install_sample_catalog(conn)
    dialog = ProfileImportDialog(plan_import(conn, ParsedProfile({HOSTILE: 1}, 0)))
    qtbot.addWidget(dialog)
    assert not dialog._import_button.isEnabled()
    assert "nothing to import" in dialog._summary.text()


def test_confirmed_import_writes_and_reports_the_backup(
    qtbot, conn, tmp_path, monkeypatch, messages
) -> None:
    install_sample_catalog(conn)
    choose(monkeypatch, tmp_path, saved_page((ITEM_ALPHA, 450_000)))
    assert import_warframe_profile(conn, tmp_path / "import-backups") is True
    assert database.get_progress(conn, ITEM_ALPHA).highest_credited_rank == 30
    assert "1 item(s)" in messages["information"][0]
    assert len(list((tmp_path / "import-backups").glob("*.db"))) == 1


def test_cancelled_preview_changes_nothing(
    qtbot, conn, tmp_path, monkeypatch, messages
) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    before = database.list_progress(conn)
    choose(monkeypatch, tmp_path, saved_page((ITEM_EPSILON, 450_000)), accept=False)
    assert import_warframe_profile(conn, tmp_path / "import-backups") is False
    assert database.list_progress(conn) == before
    assert not (tmp_path / "import-backups").exists()
    assert messages == {"information": [], "critical": []}


def test_unreadable_file_reports_without_echoing_its_content(
    qtbot, conn, tmp_path, monkeypatch, messages
) -> None:
    install_sample_catalog(conn)
    choose(monkeypatch, tmp_path, HOSTILE)
    assert import_warframe_profile(conn, tmp_path / "import-backups") is False
    assert "No data was changed." in messages["critical"][0]
    assert "img" not in messages["critical"][0]


def test_import_refreshes_the_main_window(
    qtbot, conn, tmp_path, monkeypatch, messages, qt_config_env
) -> None:
    install_sample_catalog(conn)
    window = MainWindow(conn, tmp_path, tmp_path / "import-backups")
    qtbot.addWidget(window)
    choose(monkeypatch, tmp_path, saved_page((ITEM_ALPHA, 450_000)))
    settings = window.findChild(SettingsPage)
    with qtbot.waitSignal(settings.progress_changed):
        settings._import_profile()
    assert window._pages["Dashboard"]._earned.text() == "3,000"


def test_failed_backup_reports_that_nothing_changed(
    qtbot, conn, tmp_path, monkeypatch, messages
) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    before = database.list_progress(conn)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory")
    choose(monkeypatch, tmp_path, saved_page((ITEM_EPSILON, 450_000)))
    assert import_warframe_profile(conn, blocked) is False
    assert "No data was changed." in messages["critical"][0]
    assert messages["information"] == []
    assert database.list_progress(conn) == before


def test_file_menu_action_imports_and_refreshes(
    qtbot, conn, tmp_path, monkeypatch, messages, qt_config_env
) -> None:
    install_sample_catalog(conn)
    window = MainWindow(conn, tmp_path, tmp_path / "import-backups")
    qtbot.addWidget(window)
    choose(monkeypatch, tmp_path, saved_page((ITEM_ALPHA, 450_000)))
    action = next(
        action
        for action in window.findChildren(QAction)
        if action.text() == "&Import Warframe profile…"
    )
    action.trigger()
    assert window._pages["Dashboard"]._earned.text() == "3,000"


def cells(table) -> list[list[str]]:
    return [
        [table.item(row, column).text() for column in range(table.columnCount())]
        for row in range(table.rowCount())
    ]


def test_preview_lists_source_changes_and_the_rank_check(qtbot, conn) -> None:
    install_source_catalog(conn)
    text = full_profile(
        ("/Lotus/Unknown", 1),
        missions=(
            mission("SolNode1", Tier=1),
            mission("EarthToVenusJunction"),
            mission(HOSTILE),
        ),
        skills={"LPS_PILOTING": 4},
        level=30,
    )
    dialog = ProfileImportDialog(plan_import(conn, parse_profile(text)))
    qtbot.addWidget(dialog)
    assert cells(dialog._source_table) == [
        ["Gaia", "Mission", "Earth", "Not completed", "Completed, Steel Path"],
        ["Venus Junction", "Junction", "Earth", "Not completed", "Completed"],
        ["Piloting", "Intrinsic", "Railjack", "Rank 0 / 10", "Rank 4 / 10"],
    ]
    assert dialog._table.isHidden() and not dialog._source_table.isHidden()
    summary = dialog._summary.text()
    assert "3 mission(s), Junction(s), and Intrinsic(s) will be updated" in summary
    assert "Your profile gives rank 30" in summary
    assert "Mastery is missing" in summary
    assert dialog._not_imported.toPlainText() == f"/Lotus/Unknown\n{HOSTILE}"
    for label in dialog.findChildren(QLabel):
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert HOSTILE not in label.text()
    assert dialog._import_button.isEnabled()


def test_preview_shows_only_the_first_unknown_identifiers(qtbot, conn) -> None:
    install_source_catalog(conn)
    text = full_profile(
        (ITEM_ALPHA, 0), skills={f"LPS_{number:05}": 1 for number in range(1_200)}
    )
    plan = plan_import(conn, parse_profile(text))
    dialog = ProfileImportDialog(plan)
    qtbot.addWidget(dialog)
    lines = dialog._not_imported.toPlainText().split("\n")
    assert len(lines) == 1_001
    assert lines[-1] == "… and 200 more"
    assert plan.state_counts[1] == 1_200
    assert any("(1,200)" in label.text() for label in dialog.findChildren(QLabel))


def test_preview_explains_why_sources_are_left_alone(qtbot, conn) -> None:
    install_source_catalog(conn)
    text = full_profile((ITEM_ALPHA, 450_000), drop=("PlayerSkills",), level=30)
    dialog = ProfileImportDialog(plan_import(conn, parse_profile(text)))
    qtbot.addWidget(dialog)
    summary = dialog._summary.text()
    assert "will not be updated" in summary
    assert "PlayerSkills" in summary
    assert "Mastery is missing" not in summary
    assert dialog._source_table.isHidden()


def test_preview_of_counts_alone_can_be_accepted(qtbot, conn) -> None:
    install_source_catalog(conn)
    dialog = ProfileImportDialog(
        plan_import(conn, parse_profile(full_profile((ITEM_ALPHA, 0))))
    )
    qtbot.addWidget(dialog)
    assert dialog._import_button.isEnabled()
    assert "only records this profile" in dialog._summary.text()


def test_confirmed_import_reports_the_sources(
    qtbot, conn, tmp_path, monkeypatch, messages
) -> None:
    install_source_catalog(conn)
    choose(
        monkeypatch,
        tmp_path,
        full_profile((ITEM_ALPHA, 450_000), missions=(mission("SolNode1"),)),
    )
    assert import_warframe_profile(conn, tmp_path / "import-backups") is True
    assert "Updated 1 mission(s)" in messages["information"][0]
    assert source_progress(conn) == {"de:SolNode1": (1, 0)}


def marked_plan(conn, **options):
    """Gaia marked on both paths and Piloting to 8; the profile confirms part."""
    install_source_catalog(conn)
    record_import(conn)
    database.set_source_marks(conn, NODE, steel_path=True)
    database.set_source_marks(conn, PILOTING, level=8)
    text = full_profile((ITEM_ALPHA, 0), **options)
    return plan_import(conn, parse_profile(text))


def test_preview_lists_confirmed_and_unconfirmed_marks(qtbot, conn) -> None:
    plan = marked_plan(
        conn, missions=(mission("SolNode1"),), skills={"LPS_PILOTING": 5}
    )
    dialog = ProfileImportDialog(plan)
    qtbot.addWidget(dialog)
    assert cells(dialog._source_table) == [
        [
            "Gaia",
            "Mission",
            "Earth",
            "Not completed (marked by you: Completed, Steel Path)",
            "Completed",
        ],
        [
            "Piloting",
            "Intrinsic",
            "Railjack",
            "Rank 0 / 10 (marked by you: Rank 8 / 10)",
            "Rank 5 / 10",
        ],
    ]
    assert cells(dialog._mark_table) == [
        ["Gaia", "Mission", "Earth", "Steel Path"],
        ["Piloting", "Intrinsic", "Railjack", "Rank 8 / 10"],
    ]
    assert "2 of them have marks you made" in dialog._summary.text()
    assert not dialog._mark_table.isHidden()
    assert not dialog._remove_marks.isHidden()
    assert dialog.remove_unconfirmed is False  # off by default
    assert dialog._import_button.isEnabled()


def test_preview_lists_only_the_first_unconfirmed_marks(qtbot, conn) -> None:
    plan = marked_plan(conn)
    plan = replace(plan, unconfirmed=plan.unconfirmed[:1] * 1_200)
    dialog = ProfileImportDialog(plan)
    qtbot.addWidget(dialog)
    assert dialog._mark_table.rowCount() == 1_000
    assert dialog._remove_marks.text() == "Remove all 1,200 marks when importing"
    assert any(
        "(1,200, the first 1,000 are listed)" in label.text()
        for label in dialog.findChildren(QLabel)
    )


def test_removing_marks_alone_enables_the_import_button(qtbot, conn) -> None:
    install_source_catalog(conn)
    # The same counts as this profile gives, so only the mark could change.
    conn.execute(
        "INSERT INTO profile_import_state VALUES "
        "(1, '2026-08-26T00:00:00Z', 1, 0, 0)"
    )
    database.set_source_marks(conn, NODE, level=1)
    plan = plan_import(conn, parse_profile(full_profile(("/Lotus/Unknown", 0))))
    dialog = ProfileImportDialog(plan)
    qtbot.addWidget(dialog)
    assert not dialog._import_button.isEnabled()
    assert dialog._table.isHidden() and not dialog._mark_table.isHidden()
    assert "nothing to import" not in dialog._summary.text()
    dialog._remove_marks.setChecked(True)
    assert dialog._import_button.isEnabled()
    dialog._remove_marks.setChecked(False)
    assert not dialog._import_button.isEnabled()


def test_preview_without_marks_has_no_check_box(qtbot, conn) -> None:
    install_source_catalog(conn)
    dialog = ProfileImportDialog(
        plan_import(conn, parse_profile(full_profile((ITEM_ALPHA, 0))))
    )
    qtbot.addWidget(dialog)
    assert dialog._mark_table.isHidden() and dialog._remove_marks.isHidden()


def test_preview_shows_a_marked_name_as_it_is(qtbot, conn) -> None:
    install_source_catalog(conn, [make_source("SolNode9", name=HOSTILE)])
    record_import(conn)
    database.set_source_marks(conn, "de:SolNode9", level=1)
    dialog = ProfileImportDialog(
        plan_import(conn, parse_profile(full_profile((ITEM_ALPHA, 0))))
    )
    qtbot.addWidget(dialog)
    assert dialog._mark_table.item(0, 0).text() == HOSTILE
    for label in dialog.findChildren(QLabel):
        assert HOSTILE not in label.text()


@pytest.mark.parametrize(
    ("remove", "stored"), [(False, (0, 0, 1, 0)), (True, None)]
)
def test_the_check_box_decides_what_happens_to_marks(
    qtbot, conn, tmp_path, monkeypatch, messages, remove, stored
) -> None:
    install_source_catalog(conn)
    record_import(conn)
    database.set_source_marks(conn, NODE, level=1)
    choose(monkeypatch, tmp_path, full_profile((ITEM_ALPHA, 450_000)))

    def confirm(dialog):
        dialog._remove_marks.setChecked(remove)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ProfileImportDialog, "exec", confirm)
    assert import_warframe_profile(conn, tmp_path / "import-backups") is True
    assert stored_values(conn).get(NODE) == stored
    assert ("Removed your unconfirmed marks" in messages["information"][0]) is remove
