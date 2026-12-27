"""Tests for the catalog builder tool."""

import importlib.util
import json
from pathlib import Path

import pytest

from tenno_ledger.snapshot import deserialize_snapshot, validate_snapshot

from test_source_cache import SAMPLE_STAR_CHART_POINTS, sample_cache

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "build_catalog", ROOT / "tools" / "build_catalog.py"
)
build_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_catalog)


def use_star_chart_maximum(monkeypatch, tmp_path: Path, points: int) -> None:
    """Build with the reviewed overrides, but the small sample's maximum."""
    overrides = json.loads(build_catalog.OVERRIDES_PATH.read_text(encoding="utf-8"))
    overrides["star_chart_maximum"]["points"] = points
    path = tmp_path / "overrides.json"
    path.write_text(json.dumps(overrides), encoding="utf-8")
    monkeypatch.setattr(build_catalog, "OVERRIDES_PATH", path)


@pytest.fixture
def sample_overrides(tmp_path: Path, monkeypatch) -> None:
    use_star_chart_maximum(monkeypatch, tmp_path, SAMPLE_STAR_CHART_POINTS)


def test_builds_snapshot_from_source_cache(
    tmp_path: Path, sample_overrides, capsys
) -> None:
    cache_dir = sample_cache(tmp_path / "cache", star_chart=True)
    output = tmp_path / "catalog-v2.json"
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 0
    snapshot = deserialize_snapshot(output.read_text(encoding="utf-8"))
    assert [item.name for item in snapshot.items] == ["Plexus", "Skana", "Braton"]
    assert validate_snapshot(snapshot) == ()
    by_id = {source.id: source for source in snapshot.mastery_sources}
    assert by_id["de:SolNode1"].points_per_level == 30
    assert [
        external.external_id
        for external in by_id["de:ErisToSednaJunction"].external_ids
    ] == ["ErisToSednaJunction", "PlutoToSednaJunction"]
    # 2 sample nodes and the 42 reviewed missions, 1 Junction, 9 Intrinsics.
    assert "mastery sources: 44 nodes, 1 Junctions, 9 Intrinsics" in (
        capsys.readouterr().out
    )
    # Source metadata comes from the cache, not from the fixtures.
    assert {source.name for source in snapshot.sources} == {
        "de-public-export",
        "warframe-wiki",
    }


def test_builds_bundled_snapshot_from_fixtures(tmp_path: Path) -> None:
    output = tmp_path / "catalog-v2.json"
    assert build_catalog.main(["--fixtures", "--output", str(output)]) == 0
    snapshot = deserialize_snapshot(output.read_text(encoding="utf-8"))
    # The demo fixtures cover every reviewed disposition path: a normal
    # weapon, an uncounted exalted weapon, and a K-Drive board that has
    # no Wiki entry at all. The Plexus comes from the reviewed overrides.
    assert len(snapshot.items) == 14
    assert validate_snapshot(snapshot) == ()
    # The fixtures have no Star Chart input: only the reviewed Intrinsics.
    assert len(snapshot.mastery_sources) == 9
    assert {source.kind.value for source in snapshot.mastery_sources} == {
        "intrinsic"
    }
    uncounted = [item for item in snapshot.items if not item.is_mastery_counted]
    assert [item.name for item in uncounted] == ["Artemis Bow"]
    kdrive = next(item for item in snapshot.items if item.name == "Flatbelly")
    assert kdrive.category == "modular"
    assert kdrive.subcategory == "k_drive"
    assert kdrive.mastery_policy.points_per_rank == 200


def test_wrong_star_chart_maximum_blocks_the_build(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    use_star_chart_maximum(monkeypatch, tmp_path, SAMPLE_STAR_CHART_POINTS + 1)
    cache_dir = sample_cache(tmp_path / "cache", star_chart=True)
    output = tmp_path / "catalog-v2.json"
    output.write_text("last valid output", encoding="utf-8")
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 1
    assert output.read_text(encoding="utf-8") == "last valid output"
    error = capsys.readouterr().err
    assert "mastery source: nodes and Junctions add up to 1050 points" in error
    assert "no output written" in error


def test_cache_without_star_chart_blocks_the_build(
    tmp_path: Path, capsys
) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    output = tmp_path / "catalog-v2.json"
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 1
    assert not output.exists()
    assert "run tools/fetch_sources.py again" in capsys.readouterr().err


def test_unreviewed_record_blocks_the_build(tmp_path: Path, sample_overrides) -> None:
    """A source record without a disposition must stop the build."""
    cache_dir = sample_cache(tmp_path / "cache", star_chart=True)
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

    output = tmp_path / "catalog-v2.json"
    assert build_catalog.main(["--sources", str(cache_dir), "--output", str(output)]) == 1
    assert not output.exists()


def test_missing_cache_fails_without_writing_output(tmp_path: Path) -> None:
    output = tmp_path / "catalog-v2.json"
    try:
        code = build_catalog.main(
            ["--sources", str(tmp_path / "absent"), "--output", str(output)]
        )
    except Exception as exc:  # pragma: no cover - surfaced for a clear failure
        raise AssertionError(f"unexpected exception: {exc!r}") from exc
    assert code != 0
    assert not output.exists()
