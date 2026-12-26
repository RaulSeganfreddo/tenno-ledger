"""GUI tests for the Warframe profile import flow."""

import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox

from tenno_ledger import db as database
from tenno_ledger.services.profile_import import ParsedProfile, plan_import
from tenno_ledger.ui import profile_import as import_ui
from tenno_ledger.ui.main_window import MainWindow
from tenno_ledger.ui.profile_import import (
    ProfileImportDialog,
    import_warframe_profile,
)
from tenno_ledger.ui.settings import SettingsPage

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
    assert window._pages["Dashboard"]._earned_value.text() == "3,000"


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
    assert window._pages["Dashboard"]._earned_value.text() == "3,000"
