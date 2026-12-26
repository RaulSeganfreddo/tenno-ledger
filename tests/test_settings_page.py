"""GUI tests for the Settings page and its export/restore helpers."""

import json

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
    assert payload["schema_version"] == 1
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
