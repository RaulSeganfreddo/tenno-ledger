import json

import pytest

from tenno_ledger.models import (
    CatalogItem,
    CreditGate,
    ExternalId,
    MasteryKind,
    MasteryPolicy,
    MasterySource,
    MasterySourceKind,
    RankUnlock,
    SourceReference,
)
from tenno_ledger.services import catalog as catalog_module
from tenno_ledger.services.catalog import (
    BundledSnapshotMissing,
    CatalogConflictError,
    CatalogReductionError,
    InvalidSnapshotError,
    InstallResult,
    diff_snapshot,
    install_bundled_catalog,
)
from tenno_ledger.snapshot import (
    ReductionReview,
    SourceMetadata,
    build_snapshot,
    serialize,
)

ITEM_X = "de:/Lotus/Items/X"
ITEM_Y = "de:/Lotus/Items/Y"
ITEM_Z = "de:/Lotus/Items/Z"
SHARED_EXTERNAL = "/Lotus/SharedExternal"

POLICY_STANDARD = MasteryPolicy(
    MasteryKind.PER_RANK, 30, 100, CreditGate.NONE, RankUnlock.FIXED
)


def make_item(
    item_id: str,
    *,
    name: str | None = None,
    external: str | None = None,
    external_name: str | None = None,
    category: str = "weapon",
    policy: MasteryPolicy = POLICY_STANDARD,
) -> CatalogItem:
    display_name = item_id if name is None else name
    external_id = external if external is not None else item_id.removeprefix("de:")
    external_label = external_name if external_name is not None else display_name
    return CatalogItem(
        id=item_id,
        name=display_name,
        category=category,
        mastery_policy=policy,
        is_mastery_counted=True,
        is_modular=False,
        external_ids=(ExternalId("de", external_id, external_label),),
        provenance={"name": SourceReference("de", external_id)},
    )


def snapshot_text(items: list[CatalogItem]) -> str:
    source = SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )
    snapshot = build_snapshot(
        items, [source], generated_at="2026-08-26T12:00:00Z"
    )
    return serialize(snapshot)


def install(conn, items: list[CatalogItem]) -> InstallResult:
    return install_bundled_catalog(conn, snapshot_text=snapshot_text(items))


def progress_snapshot(conn) -> list[tuple]:
    return [
        tuple(row)
        for row in conn.execute(
            "SELECT * FROM user_item_progress ORDER BY item_id"
        ).fetchall()
    ]


def seed_progress(conn) -> None:
    conn.execute(
        "INSERT INTO user_item_progress (item_id, highest_credited_rank, "
        "owned, crafted, last_known_name, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (ITEM_X, 15, 1, 1, "X", "2026-08-26T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO user_item_progress (item_id, highest_credited_rank, "
        "updated_at) VALUES (?, ?, ?)",
        ("ghost:unknown", 40, "2026-08-26T00:00:00Z"),
    )


def test_first_install_populates_catalog_and_metadata(conn) -> None:
    result = install(conn, [make_item(ITEM_X, name="X"), make_item(ITEM_Y, name="Y")])
    assert result.skipped is False
    assert result.diff.added == (ITEM_X, ITEM_Y)
    assert result.diff.unchanged == ()
    assert result.diff.changed == ()
    assert result.diff.reactivated == ()
    assert result.diff.inactive == ()

    row = conn.execute(
        "SELECT * FROM catalog_items WHERE id = ?", (ITEM_X,)
    ).fetchone()
    assert row["name"] == "X"
    assert row["category"] == "weapon"
    assert row["mastery_kind"] == "per_rank"
    assert row["max_rank"] == 30
    assert row["points_per_rank"] == 100
    assert row["credit_gate"] == "none"
    assert row["rank_unlock"] == "fixed"
    assert row["is_mastery_counted"] == 1
    assert row["is_active"] == 1
    assert row["first_seen_snapshot"] == result.sha256
    assert row["last_seen_snapshot"] == result.sha256
    assert '"de"' in row["provenance_json"]

    external = conn.execute(
        "SELECT * FROM catalog_external_ids WHERE item_id = ?", (ITEM_X,)
    ).fetchone()
    assert external["source"] == "de"
    assert external["external_id"] == "/Lotus/Items/X"
    assert external["external_name"] == "X"

    snapshot_row = conn.execute(
        "SELECT * FROM catalog_snapshots WHERE sha256 = ?", (result.sha256,)
    ).fetchone()
    assert snapshot_row["schema_version"] == 2
    assert snapshot_row["generated_at"] == "2026-08-26T12:00:00Z"
    assert snapshot_row["applied_at"].endswith("Z")
    assert "example.invalid" in snapshot_row["source_metadata_json"]


def test_reapply_same_snapshot_is_idempotent(conn) -> None:
    text = snapshot_text([make_item(ITEM_X)])
    first = install_bundled_catalog(conn, snapshot_text=text)
    second = install_bundled_catalog(conn, snapshot_text=text)
    assert second.skipped is True
    assert second.diff is None
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM catalog_snapshots"
    ).fetchone()["n"]
    assert count == 1


def test_upgrade_adds_changes_tombstones_and_reactivates(conn) -> None:
    install(conn, [make_item(ITEM_X, name="X"), make_item(ITEM_Y, name="Y")])

    upgrade = install(
        conn,
        [
            make_item(ITEM_X, name="X Prime"),
            make_item(ITEM_Z, name="Z"),
        ],
    )
    assert upgrade.diff.added == (ITEM_Z,)
    assert upgrade.diff.changed == (ITEM_X,)
    assert upgrade.diff.inactive == (ITEM_Y,)
    assert upgrade.diff.reactivated == ()

    row = conn.execute(
        "SELECT name, is_active FROM catalog_items WHERE id = ?", (ITEM_X,)
    ).fetchone()
    assert row["name"] == "X Prime"
    assert row["is_active"] == 1
    row = conn.execute(
        "SELECT name, is_active FROM catalog_items WHERE id = ?", (ITEM_Y,)
    ).fetchone()
    assert row["name"] == "Y"  # tombstoned, never deleted
    assert row["is_active"] == 0
    kept = conn.execute(
        "SELECT COUNT(*) AS n FROM catalog_external_ids WHERE item_id = ?",
        (ITEM_Y,),
    ).fetchone()["n"]
    assert kept == 1
    first_seen = conn.execute(
        "SELECT first_seen_snapshot, last_seen_snapshot FROM catalog_items "
        "WHERE id = ?",
        (ITEM_Y,),
    ).fetchone()
    assert first_seen["last_seen_snapshot"] != upgrade.sha256

    downgrade = install(
        conn,
        [
            make_item(ITEM_X, name="X Prime"),
            make_item(ITEM_Y, name="Y"),
            make_item(ITEM_Z, name="Z"),
        ],
    )
    assert downgrade.diff.reactivated == (ITEM_Y,)
    assert downgrade.diff.unchanged == (ITEM_X, ITEM_Z)
    row = conn.execute(
        "SELECT is_active FROM catalog_items WHERE id = ?", (ITEM_Y,)
    ).fetchone()
    assert row["is_active"] == 1
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM catalog_items"
    ).fetchone()["n"]
    assert count == 3


def test_external_id_reassignment_is_conflicted(conn) -> None:
    install(conn, [make_item(ITEM_X, external=SHARED_EXTERNAL)])
    with pytest.raises(CatalogConflictError, match="already owned"):
        install(conn, [make_item(ITEM_Y, external=SHARED_EXTERNAL)])
    row = conn.execute(
        "SELECT id FROM catalog_items WHERE id = ?", (ITEM_Y,)
    ).fetchone()
    assert row is None
    owner = conn.execute(
        "SELECT item_id FROM catalog_external_ids "
        "WHERE external_id = ?",
        (SHARED_EXTERNAL,),
    ).fetchone()
    assert owner["item_id"] == ITEM_X
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM catalog_snapshots"
    ).fetchone()["n"]
    assert count == 1


def test_conflicted_candidate_reported_by_diff(conn) -> None:
    install(conn, [make_item(ITEM_X, external=SHARED_EXTERNAL)])
    snapshot = build_snapshot(
        [make_item(ITEM_Y, external=SHARED_EXTERNAL)],
        [SourceMetadata("s", url="https://example.invalid", revision="",
                        retrieved_at="2026-08-26T00:00:00Z", sha256="")],
        generated_at="2026-08-26T12:00:00Z",
    )
    diff = diff_snapshot(conn, snapshot)
    assert len(diff.conflicted) == 1
    assert "already owned" in diff.conflicted[0]
    assert ITEM_X in diff.conflicted[0]
    assert ITEM_Y in diff.conflicted[0]


def test_duplicate_ids_snapshot_is_rejected(conn) -> None:
    duplicate = [make_item(ITEM_X, name="A"), make_item(ITEM_X, name="B")]
    with pytest.raises(InvalidSnapshotError, match="duplicate"):
        install(conn, duplicate)
    assert (
        conn.execute("SELECT COUNT(*) AS n FROM catalog_items").fetchone()["n"]
        == 0
    )


def test_empty_snapshot_is_rejected(conn) -> None:
    with pytest.raises(InvalidSnapshotError, match="no items"):
        install(conn, [])


def test_exception_before_transaction_leaves_database_unchanged(
    conn, monkeypatch
) -> None:
    seed_progress(conn)
    baseline = progress_snapshot(conn)
    monkeypatch.setattr(
        catalog_module,
        "deserialize_snapshot",
        lambda text: (_ for _ in ()).throw(RuntimeError("parse failure")),
    )
    with pytest.raises(RuntimeError, match="parse failure"):
        install(conn, [make_item(ITEM_X)])
    assert (
        conn.execute("SELECT COUNT(*) AS n FROM catalog_items").fetchone()["n"]
        == 0
    )
    assert progress_snapshot(conn) == baseline


def test_exception_during_apply_rolls_back_everything(conn, monkeypatch) -> None:
    seed_progress(conn)
    baseline = progress_snapshot(conn)

    def exploding_writer(connection, snapshot, sha256, diff):
        connection.execute(
            "INSERT INTO catalog_items ("
            "id, name, category, mastery_kind, max_rank, points_per_rank, "
            "credit_gate, rank_unlock, is_mastery_counted, is_modular, "
            "provenance_json, is_active, first_seen_snapshot, "
            "last_seen_snapshot, updated_at"
            ") VALUES ("
            "'partial:id', 'Partial', 'weapon', 'per_rank', 30, 100, "
            "'none', 'fixed', 1, 0, '{}', 1, 'x', 'x', "
            "'2026-08-26T00:00:00Z')"
        )
        raise RuntimeError("apply failure")

    monkeypatch.setattr(
        catalog_module, "_write_catalog_rows", exploding_writer
    )
    with pytest.raises(RuntimeError, match="apply failure"):
        install(conn, [make_item(ITEM_X)])
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE id LIKE 'partial%'"
        ).fetchone()["n"]
        == 0
    )
    assert (
        conn.execute("SELECT COUNT(*) AS n FROM catalog_snapshots").fetchone()["n"]
        == 0
    )
    assert progress_snapshot(conn) == baseline


@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "invalid",
        "conflict",
        "apply_failure",
    ],
)
def test_catalog_outcomes_never_touch_progress(conn, monkeypatch, scenario: str) -> None:
    seed_progress(conn)
    baseline = progress_snapshot(conn)
    if scenario == "success":
        install(conn, [make_item(ITEM_X, name="X")])
    elif scenario == "invalid":
        with pytest.raises(InvalidSnapshotError):
            install(conn, [])
    elif scenario == "conflict":
        install(conn, [make_item(ITEM_X, external=SHARED_EXTERNAL)])
        with pytest.raises(CatalogConflictError):
            install(conn, [make_item(ITEM_Y, external=SHARED_EXTERNAL)])
    elif scenario == "apply_failure":
        def exploding_writer(connection, snapshot, sha256, diff):
            raise RuntimeError("apply failure")

        monkeypatch.setattr(
            catalog_module, "_write_catalog_rows", exploding_writer
        )
        with pytest.raises(RuntimeError):
            install(conn, [make_item(ITEM_X)])
    assert progress_snapshot(conn) == baseline


def _source_metadata() -> SourceMetadata:
    return SourceMetadata(
        name="de-public-export",
        url="https://example.invalid/manifest",
        revision="r1",
        retrieved_at="2026-08-26T00:00:00Z",
        sha256="abc",
    )


def bulk_items(count: int, *, offset: int = 0) -> list[CatalogItem]:
    return [
        make_item(f"de:/Lotus/Bulk/{offset + index:04d}", name=f"Bulk {index:04d}")
        for index in range(count)
    ]


def test_large_reduction_requires_reviewed_acknowledgement(conn) -> None:
    seed_progress(conn)
    baseline = progress_snapshot(conn)
    install(conn, bulk_items(30))
    with pytest.raises(CatalogReductionError, match="reviewed acknowledgement"):
        install(conn, bulk_items(10))
    # The refused candidate changed nothing: catalog and progress intact.
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        == 30
    )
    assert (
        conn.execute("SELECT COUNT(*) AS n FROM catalog_snapshots").fetchone()["n"]
        == 1
    )
    assert progress_snapshot(conn) == baseline


def test_matching_reviewed_acknowledgement_allows_reduction(conn) -> None:
    install(conn, bulk_items(30))
    reviewed = build_snapshot(
        bulk_items(10),
        [_source_metadata()],
        generated_at="2026-08-26T12:00:00Z",
        reduction_review=ReductionReview(
            reason="Reviewed source removal", removed_items=20
        ),
    )
    result = install_bundled_catalog(conn, snapshot_text=serialize(reviewed))
    assert result.skipped is False
    assert len(result.diff.inactive) == 20
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        == 10
    )
    # Missing records are tombstoned, never deleted.
    assert (
        conn.execute("SELECT COUNT(*) AS n FROM catalog_items").fetchone()["n"]
        == 30
    )


def test_stale_reviewed_acknowledgement_is_rejected(conn) -> None:
    install(conn, bulk_items(30))
    reviewed = build_snapshot(
        bulk_items(10),
        [_source_metadata()],
        generated_at="2026-08-26T12:00:00Z",
        reduction_review=ReductionReview(
            reason="Reviewed an older plan", removed_items=5
        ),
    )
    with pytest.raises(CatalogReductionError, match="stale"):
        install_bundled_catalog(conn, snapshot_text=serialize(reviewed))


def test_small_reduction_needs_no_acknowledgement(conn) -> None:
    install(conn, bulk_items(30))
    result = install(conn, bulk_items(29))
    assert len(result.diff.inactive) == 1


def test_reduction_below_fraction_limit_needs_no_acknowledgement(conn) -> None:
    install(conn, bulk_items(300))
    install(conn, bulk_items(280))
    assert (
        conn.execute(
            "SELECT COUNT(*) AS n FROM catalog_items WHERE is_active = 1"
        ).fetchone()["n"]
        == 280
    )


def test_missing_bundled_snapshot_is_a_catalog_error(conn, monkeypatch) -> None:
    monkeypatch.setattr(
        catalog_module, "BUNDLED_SNAPSHOT_PATH", "resources/does-not-exist.json"
    )
    with pytest.raises(BundledSnapshotMissing, match="missing or unreadable"):
        install_bundled_catalog(conn)


def test_mastery_sources_are_not_installed_and_progress_is_untouched(conn) -> None:
    source = MasterySource(
        id="de:SolNode1",
        kind=MasterySourceKind.NODE,
        name="Alpha",
        group="Earth",
        max_level=1,
        points_per_level=24,
        external_ids=(ExternalId("de", "SolNode1"),),
        provenance={"name": SourceReference("wiki", "SolNode1")},
    )
    snapshot = build_snapshot(
        [make_item(ITEM_X, name="X")],
        [SourceMetadata("de-public-export", "", "r1", "2026-08-26T00:00:00Z", "a")],
        generated_at="2026-08-26T12:00:00Z",
        mastery_sources=[source],
    )
    seed_progress(conn)
    before = progress_snapshot(conn)

    result = install_bundled_catalog(conn, snapshot_text=serialize(snapshot))

    assert result.diff.added == (ITEM_X,)
    assert progress_snapshot(conn) == before
    ids = [row["id"] for row in conn.execute("SELECT id FROM catalog_items")]
    assert ids == [ITEM_X]


def test_version_1_snapshot_is_refused_for_its_version(conn) -> None:
    payload = json.loads(snapshot_text([make_item(ITEM_X)]))
    payload["schema_version"] = 1
    del payload["mastery_sources"]
    with pytest.raises(InvalidSnapshotError, match="schema_version 1, expected 2"):
        install_bundled_catalog(conn, snapshot_text=json.dumps(payload))
