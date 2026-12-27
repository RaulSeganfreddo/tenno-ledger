"""GUI tests for the Settings page and its export/restore helpers."""

import json
import sqlite3

import pytest
from PySide6.QtWidgets import QMessageBox

from tenno_ledger import db as database
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.backup import export_progress
from tenno_ledger.ui import settings as settings_module
from tenno_ledger.ui.settings import (
    SettingsPage,
    export_personal_state,
    restore_personal_state,
)

from source_helpers import (
    install_source_catalog,
    personal_rows,
    seed_source_progress,
)
from ui_helpers import ITEM_BRAVO, install_sample_catalog, seed_progress


def make_page(qtbot, conn, tmp_path) -> SettingsPage:
    page = SettingsPage(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(page)
    return page


def _patch_messages(monkeypatch):
    questions: list[str] = []
    infos: list[str] = []
    criticals: list[str] = []

    def question(parent, title, text, buttons=QMessageBox.StandardButton.Yes,
                 default=QMessageBox.StandardButton.No):
        questions.append(text)
        return QMessageBox.StandardButton.Yes

    def information(parent, title, text):
        infos.append(text)

    def critical(parent, title, text):
        criticals.append(text)

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(information))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(critical))
    return questions, infos, criticals


def test_theme_defaults_to_dark_and_toggles(qtbot, conn, tmp_path, qt_config_env) -> None:
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication, QWidget

    page = make_page(qtbot, conn, tmp_path)
    assert page._theme_combo.currentData() == "dark"
    app = QApplication.instance()

    def window_lightness() -> int:
        return QWidget().palette().color(QPalette.ColorRole.Window).lightness()

    page._theme_combo.setCurrentIndex(page._theme_combo.findData("light"))
    assert QSettings().value("ui/theme") == "light"
    assert window_lightness() > 200
    page._theme_combo.setCurrentIndex(page._theme_combo.findData("dark"))
    assert QSettings().value("ui/theme") == "dark"
    assert window_lightness() < 100
    assert app is not None


def test_export_writes_versioned_file(qtbot, conn, tmp_path, monkeypatch) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    _, _, criticals = _patch_messages(monkeypatch)
    target = tmp_path / "export.json"
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(target), "")),
    )
    assert export_personal_state(conn, tmp_path, None) is True
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 2
    assert payload["app"] == "tenno-ledger"
    assert len(payload["items"]) == 3
    assert criticals == []


def test_export_cancel_writes_nothing(qtbot, conn, tmp_path, monkeypatch) -> None:
    install_sample_catalog(conn)
    _patch_messages(monkeypatch)
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: ("", "")),
    )
    assert export_personal_state(conn, tmp_path, None) is False


def test_restore_replaces_progress_after_confirmation(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    source_text = export_progress(conn)
    export_path = tmp_path / "export.json"
    export_path.write_text(source_text, encoding="utf-8")

    # Wipe one row locally so the restore demonstrably replaces state.
    database.set_progress_owned(conn, ITEM_BRAVO, True)
    database.upsert_progress(
        conn, UserItemProgress(item_id="ghost:extra", owned=True)
    )
    before_restore = {row.item_id for row in database.list_progress(conn)}

    questions, infos, _ = _patch_messages(monkeypatch)
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: (str(export_path), "")),
    )
    assert restore_personal_state(
        conn, tmp_path / "backups", tmp_path, None
    ) is True
    after_restore = {row.item_id for row in database.list_progress(conn)}
    assert "ghost:extra" in before_restore
    assert "ghost:extra" not in after_restore
    assert questions and "replace" in questions[0].lower()
    assert any("3 item(s)" in text for text in infos)
    assert list((tmp_path / "backups").glob("*.db"))


def test_restore_rejects_invalid_file_without_changes(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{broken", encoding="utf-8")
    before = database.list_progress(conn)
    questions, _, criticals = _patch_messages(monkeypatch)
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: (str(bad_path), "")),
    )
    assert restore_personal_state(
        conn, tmp_path / "backups", tmp_path, None
    ) is False
    assert database.list_progress(conn) == before
    assert questions == []
    assert criticals and "not a valid personal-state export" in criticals[0]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\xff\xfe\x00broken", "could not be read"),
        (b'{"schema_version": "<b>1</b>"}', "&lt;b&gt;1&lt;/b&gt;"),
    ],
)
def test_restore_explains_an_unreadable_file(
    qtbot, conn, tmp_path, monkeypatch, content, message
) -> None:
    bad_path = tmp_path / "bad.json"
    bad_path.write_bytes(content)
    _, _, criticals = _patch_messages(monkeypatch)
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: (str(bad_path), "")),
    )
    assert restore_personal_state(conn, tmp_path / "b", tmp_path, None) is False
    assert len(criticals) == 1 and message in criticals[0]


def test_restore_explains_a_database_failure(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_sample_catalog(conn)
    seed_progress(conn)
    payload = json.loads(export_progress(conn))
    before = database.list_progress(conn)

    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    for step in ("preview_restore", "restore_progress"):
        with monkeypatch.context() as patch:
            patch.setattr(settings_module.backup, step, locked)
            restored, _, infos, criticals = _restore_file(
                conn, tmp_path, patch, payload
            )
        assert restored is False and infos == []
        assert len(criticals) == 1 and "database is locked" in criticals[0]
        assert "not changed" in criticals[0] or "No data" in criticals[0]
    assert database.list_progress(conn) == before


def _restore_file(conn, tmp_path, monkeypatch, payload: dict):
    path = tmp_path / "export.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(
        settings_module.QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *args, **kwargs: (str(path), "")),
    )
    questions, infos, criticals = _patch_messages(monkeypatch)
    restored = restore_personal_state(conn, tmp_path / "backups", tmp_path, None)
    return restored, questions, infos, criticals


def test_restore_confirmation_covers_sources(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    seed_progress(conn)
    seed_source_progress(conn)
    payload = json.loads(export_progress(conn))
    restored, questions, infos, _ = _restore_file(
        conn, tmp_path, monkeypatch, payload
    )
    assert restored is True
    assert "All current personal progress will be replaced" in questions[0]
    assert "3 Star Chart, Junction, and Intrinsic record(s)" in questions[0]
    assert "2 known and 1 unresolved" in questions[0]
    assert "one of 2026-08-26" in questions[0]
    assert "Restored 3 Star Chart" in infos[0]

    payload["profile_import"] = None
    _, questions, _, _ = _restore_file(conn, tmp_path, monkeypatch, payload)
    assert "current record of one is removed" in questions[0]


def test_restore_confirmation_of_an_older_file_keeps_sources(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    seed_source_progress(conn)
    before = personal_rows(conn)
    payload = json.loads(export_progress(conn))
    payload["schema_version"] = 1
    del payload["sources"], payload["profile_import"]
    restored, questions, infos, _ = _restore_file(
        conn, tmp_path, monkeypatch, payload
    )
    assert restored is True
    assert "older version" in questions[0]
    assert "All current equipment progress will be replaced" in questions[0]
    assert "are kept" in questions[0]
    assert "progress was kept" in infos[0]
    assert personal_rows(conn) == before


def test_restore_shows_untrusted_source_text_as_plain_text(
    qtbot, conn, tmp_path, monkeypatch
) -> None:
    install_source_catalog(conn)
    payload = json.loads(export_progress(conn))
    row = {
        "source_id": "<b>x</b>",
        "level": 1,
        "steel_path": False,
        "updated_at": "2026-08-26T00:00:00Z",
    }
    payload["sources"] = [row, row]
    restored, questions, _, criticals = _restore_file(
        conn, tmp_path, monkeypatch, payload
    )
    assert restored is False and questions == []
    assert "&lt;b&gt;x&lt;/b&gt;" in criticals[0]
    assert "<b>" not in criticals[0]
