"""Acceptance tests for the release criteria.

These cover the behaviours the application promises: offline
startup, profile persistence across restarts, personal rows surviving a
newer bundled snapshot, and truthful Mastery terminology on every UI
surface. They complement the focused unit and GUI suites.
"""

import socket

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QWidget,
)

from tenno_ledger import config
from tenno_ledger.app import bootstrap
from tenno_ledger.db import (
    catalog_overview,
    get_catalog_overview,
    get_progress,
    mastery_totals,
    overview_policy,
    upsert_progress,
)
from tenno_ledger.models import UserItemProgress
from tenno_ledger.services.catalog import install_bundled_catalog
from tenno_ledger.services.profile_import import (
    apply_import,
    parse_profile,
    plan_import,
)
from tenno_ledger.snapshot import SourceMetadata, build_snapshot, serialize
from tenno_ledger.ui.main_window import MainWindow

from source_helpers import (
    full_profile,
    install_source_catalog,
    seed_source_progress,
)
from ui_helpers import (
    GHOST,
    ITEM_ALPHA,
    ITEM_BRAVO,
    ITEM_EPSILON,
    POLICY_WEAPON,
    add_unresolved,
    install_sample_catalog,
    item as make_catalog_item,
    sample_items,
    seed_progress,
)

# Phrases that would present a partial total as an account-wide value.
CLAIMS = ("account mastery", "mastery rank", "next rank", "total mastery")
# ...unless they appear inside one of these explicit disclaimers.
DISCLAIMERS = (
    "not account mastery",
    "not a distance to the next mastery rank",
)


def test_starts_and_stays_usable_without_network(
    qtbot, qt_config_env, demo_catalog, monkeypatch
) -> None:
    """The application runs with networking disabled."""

    def blocked(*args, **kwargs):
        raise AssertionError("runtime network access was attempted")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    # Prove the blocker itself works before trusting the result below.
    with pytest.raises(AssertionError, match="network access"):
        socket.create_connection(("example.invalid", 443))

    result = bootstrap(config.data_dir(), config.backups_dir())
    window = MainWindow(
        result.connection,
        data_dir=config.data_dir(),
        backups_dir=config.backups_dir(),
    )
    qtbot.addWidget(window)
    window.show()
    try:
        for row in range(window._navigation.count()):
            window._navigation.setCurrentRow(row)
        names = [
            window._navigation.item(row).text()
            for row in range(window._navigation.count())
        ]
        assert names[:3] == ["Dashboard", "Catalog", "Warframes"]
        assert names[-1] == "Settings"
        assert window._status_label.text()
    finally:
        window.close()
        result.connection.close()


def test_profile_survives_close_and_reopen(qt_config_env, demo_catalog) -> None:
    """A populated profile is reopened without data loss."""
    first = bootstrap(config.data_dir(), config.backups_dir())
    try:
        rows = catalog_overview(first.connection)
        target = next(
            row for row in rows if row.is_mastery_counted and not row.unresolved
        )
        upsert_progress(
            first.connection,
            UserItemProgress(
                item_id=target.item_id,
                highest_credited_rank=min(7, target.max_rank),
                gilded=True,
                owned=True,
                crafted=True,
                forma_count=1,
                priority=3,
                notes="kept across restarts",
            ),
            policy=overview_policy(target),
        )
        before = get_progress(first.connection, target.item_id)
    finally:
        first.connection.close()

    second = bootstrap(config.data_dir(), config.backups_dir())
    try:
        after = get_progress(second.connection, target.item_id)
        assert after == before
        assert after.notes == "kept across restarts"
        assert after.priority == 3
        # Reopening reinstalls nothing: the recorded snapshot is skipped.
        assert second.catalog_warning is None
        assert (
            second.connection.execute(
                "SELECT COUNT(*) AS n FROM catalog_snapshots"
            ).fetchone()["n"]
            == 1
        )
    finally:
        second.connection.close()


def _snapshot_text(items) -> str:
    source = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r2",
        retrieved_at="2026-08-27T00:00:00Z",
        sha256="def",
    )
    return serialize(
        build_snapshot(items, [source], generated_at="2026-08-27T12:00:00Z")
    )


def test_newer_snapshot_leaves_personal_rows_byte_identical(conn) -> None:
    """An upgrade cannot alter personal-progress rows."""
    install_sample_catalog(conn)
    seed_progress(conn)
    add_unresolved(conn, name="Ghost")
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True, owned=True
        ),
        policy=overview_policy(epsilon),
    )
    baseline = [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM user_item_progress ORDER BY item_id"
        ).fetchall()
    ]

    # A newer snapshot: Epsilon disappears, Alpha is renamed, Zeta appears.
    upgraded = [
        make_catalog_item(ITEM_ALPHA, "Alpha Prime", "primary", POLICY_WEAPON, True),
        sample_items()[1],
        sample_items()[2],
        sample_items()[3],
        make_catalog_item("de:/Lotus/Items/Zeta", "Zeta", "primary", POLICY_WEAPON, True),
    ]
    result = install_bundled_catalog(conn, snapshot_text=_snapshot_text(upgraded))
    assert len(result.diff.inactive) == 1
    assert result.diff.added == ("de:/Lotus/Items/Zeta",)

    after = [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM user_item_progress ORDER BY item_id"
        ).fetchall()
    ]
    assert after == baseline
    # The missing record is tombstoned, never deleted, and its Mastery
    # stays in the headline total.
    assert get_catalog_overview(conn, ITEM_EPSILON).is_active is False
    totals = mastery_totals(conn)
    assert totals.earned_inactive_mastery == 3000
    assert totals.inactive_tracked_items == 1
    assert totals.unresolved_items == 1
    assert get_progress(conn, GHOST) is not None


def _iter_ui_texts(widget) -> list[str]:
    """Every user-visible string reachable from a widget tree."""
    texts: list[str] = []
    for child in widget.findChildren(QWidget):
        for attribute in ("text", "title", "placeholderText"):
            value = getattr(child, attribute, None)
            if callable(value):
                value = value()
            if isinstance(value, str) and value:
                texts.append(value)
        if isinstance(child, QComboBox):
            texts.extend(
                child.itemText(index) for index in range(child.count())
            )
        if isinstance(child, QTableView):
            model = child.model()
            if model is not None:
                for column in range(model.columnCount()):
                    header = model.headerData(
                        column,
                        Qt.Orientation.Horizontal,
                        Qt.ItemDataRole.DisplayRole,
                    )
                    if header:
                        texts.append(str(header))
    texts.extend(
        action.text() for action in widget.findChildren(QAction) if action.text()
    )
    texts.extend(group.title() for group in widget.findChildren(QGroupBox))
    texts.extend(label.text() for label in widget.findChildren(QLabel))
    texts.extend(button.text() for button in widget.findChildren(QPushButton))
    texts.extend(check.text() for check in widget.findChildren(QCheckBox))
    texts.extend(field.placeholderText() for field in widget.findChildren(QLineEdit))
    return [text for text in texts if text]


def _assert_no_mastery_claims(texts) -> None:
    for text in texts:
        lowered = text.casefold()
        for disclaimer in DISCLAIMERS:
            lowered = lowered.replace(disclaimer, "")
        for claim in CLAIMS:
            assert claim not in lowered, f"untruthful Mastery claim: {text!r}"


def test_no_ui_surface_claims_account_mastery(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    """Only the documented, disclaimed totals are shown anywhere."""
    install_sample_catalog(conn)
    seed_progress(conn)
    add_unresolved(conn)
    window = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(window)
    for row in range(window._navigation.count()):
        window._navigation.setCurrentRow(row)
    _assert_no_mastery_claims(_iter_ui_texts(window))

    # The side panel fills in only once an item is selected.
    window.open_item(ITEM_ALPHA)
    texts = _iter_ui_texts(window)
    assert "Mark as mastered" in texts or "Mastered" in texts
    _assert_no_mastery_claims(texts)


def test_no_ui_surface_claims_account_mastery_after_an_equipment_import(
    qtbot, conn, tmp_path, qt_config_env
) -> None:
    """The sources in the catalog are no reason to show an account total.

    Neither is stored progress on them: only a complete import is.
    """
    install_source_catalog(conn)
    seed_progress(conn)
    profile = parse_profile(
        full_profile((ITEM_BRAVO, 900_000), drop=("Missions",))
    )
    apply_import(conn, plan_import(conn, profile), tmp_path / "backups")
    seed_source_progress(conn)
    conn.execute("DELETE FROM profile_import_state")
    window = MainWindow(conn, tmp_path / "data", tmp_path / "backups")
    qtbot.addWidget(window)
    for row in range(window._navigation.count()):
        window._navigation.setCurrentRow(row)
    _assert_no_mastery_claims(_iter_ui_texts(window))


def test_log_text_never_claims_account_mastery(
    qt_config_env, demo_catalog, monkeypatch
) -> None:
    """The same rule covers the log file written by the application."""
    import logging

    from tenno_ledger import app as app_module
    from tenno_ledger.services.catalog import InvalidSnapshotError

    monkeypatch.setattr(config, "_LOGGING_CONFIGURED", False)
    config.configure_logging()
    try:
        first = bootstrap(config.data_dir(), config.backups_dir())
        first.connection.close()

        def broken_install(connection, *, snapshot_text=None, reviewed_reduction=None):
            raise InvalidSnapshotError("boom")

        monkeypatch.setattr(app_module, "install_bundled_catalog", broken_install)
        second = bootstrap(config.data_dir(), config.backups_dir())
        second.connection.close()
        lines = config.log_path().read_text(encoding="utf-8").splitlines()
        # A real application log line proves the assertion is not vacuous.
        assert any("bundled catalog not installed" in line for line in lines)
        _assert_no_mastery_claims(lines)
    finally:
        root = logging.getLogger()
        for handler in list(root.handlers):
            if isinstance(handler, logging.FileHandler):
                handler.close()
                root.removeHandler(handler)


def test_mastery_claim_detector_is_not_vacuous() -> None:
    """The terminology scan must actually reject a violating string."""
    with pytest.raises(AssertionError, match="untruthful"):
        _assert_no_mastery_claims(["Account Mastery: 1,234,567"])
    with pytest.raises(AssertionError, match="untruthful"):
        _assert_no_mastery_claims(["Distance to the next Mastery Rank: 3"])
    # The documented disclaimers are allowed.
    _assert_no_mastery_claims(
        [
            "They are not account Mastery and not a distance to the "
            "next Mastery Rank."
        ]
    )


def test_dashboard_bar_matches_active_catalog_scope(conn) -> None:
    """The bar covers active items only and never exceeds its maximum."""
    install_sample_catalog(conn)
    seed_progress(conn)
    epsilon = get_catalog_overview(conn, ITEM_EPSILON)
    upsert_progress(
        conn,
        UserItemProgress(
            item_id=ITEM_EPSILON, highest_credited_rank=30, gilded=True
        ),
        policy=overview_policy(epsilon),
    )
    install_bundled_catalog(conn, snapshot_text=_snapshot_text(sample_items()[:3]))
    totals = mastery_totals(conn)
    earned_active = totals.earned_mastery - totals.earned_inactive_mastery
    assert totals.earned_inactive_mastery == 3000
    assert 0 <= earned_active <= totals.tracked_mastery
    assert totals.remaining_mastery == totals.tracked_mastery - earned_active
