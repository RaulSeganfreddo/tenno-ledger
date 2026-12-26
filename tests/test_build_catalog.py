"""Tests for the catalog builder tool."""

import importlib.util
from pathlib import Path

from tenno_ledger.snapshot import deserialize_snapshot, validate_snapshot

from test_source_cache import sample_cache

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "build_catalog", ROOT / "tools" / "build_catalog.py"
)
build_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_catalog)


def test_builds_snapshot_from_source_cache(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    output = tmp_path / "catalog-v1.json"
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 0
    snapshot = deserialize_snapshot(output.read_text(encoding="utf-8"))
    assert [item.name for item in snapshot.items] == ["Plexus", "Skana", "Braton"]
    assert validate_snapshot(snapshot) == ()
    # Source metadata comes from the cache, not from the fixtures.
    assert {source.name for source in snapshot.sources} == {
        "de-public-export",
        "warframe-wiki",
    }


def test_builds_bundled_snapshot_from_fixtures(tmp_path: Path) -> None:
    output = tmp_path / "catalog-v1.json"
    assert build_catalog.main(["--fixtures", "--output", str(output)]) == 0
    snapshot = deserialize_snapshot(output.read_text(encoding="utf-8"))
    # The demo fixtures cover every reviewed disposition path: a normal
    # weapon, an uncounted exalted weapon, and a K-Drive board that has
    # no Wiki entry at all. The Plexus comes from the reviewed overrides.
    assert len(snapshot.items) == 14
    assert validate_snapshot(snapshot) == ()
    uncounted = [item for item in snapshot.items if not item.is_mastery_counted]
    assert [item.name for item in uncounted] == ["Artemis Bow"]
    kdrive = next(item for item in snapshot.items if item.name == "Flatbelly")
    assert kdrive.category == "modular"
    assert kdrive.subcategory == "k_drive"
    assert kdrive.mastery_policy.points_per_rank == 200


def test_unreviewed_record_blocks_the_build(tmp_path: Path) -> None:
    """A source record without a disposition must stop the build."""
    cache_dir = sample_cache(tmp_path / "cache")
    # Remove Braton's wiki entry: the DE record becomes unclassifiable.
    wiki_path = cache_dir / "wiki" / "Module_Weapons_data_melee.lua"
    payload = wiki_path.read_bytes()
    trimmed = payload.replace(
        b'InternalName = "/Lotus/Weapons/Tenno/Rifle/Rifle"',
        b'NotAnInternalName = "/Lotus/Weapons/Tenno/Rifle/Rifle"',
    )
    assert trimmed != payload
    wiki_path.write_bytes(trimmed)
    import json as _json

    from tenno_ledger.data.source_cache import payload_digest

    manifest_path = cache_dir / "sources.json"
    manifest = _json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["sources"]:
        if entry["path"] == "wiki/Module_Weapons_data_melee.lua":
            entry["bytes"] = len(trimmed)
            entry["sha256"] = payload_digest(trimmed)
    manifest_path.write_text(_json.dumps(manifest), encoding="utf-8")

    output = tmp_path / "catalog-v1.json"
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 1
    assert not output.exists()


def test_missing_cache_fails_without_writing_output(tmp_path: Path) -> None:
    output = tmp_path / "catalog-v1.json"
    try:
        code = build_catalog.main(
            ["--sources", str(tmp_path / "absent"), "--output", str(output)]
        )
    except Exception as exc:  # pragma: no cover - surfaced for a clear failure
        raise AssertionError(f"unexpected exception: {exc!r}") from exc
    assert code != 0
    assert not output.exists()
