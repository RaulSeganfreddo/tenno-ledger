"""Tests for the mastery source section of the catalog report tool."""

import importlib.util
from pathlib import Path

from test_source_cache import sample_cache

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "catalog_report", ROOT / "tools" / "catalog_report.py"
)
catalog_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(catalog_report)


def test_report_lists_source_counts_points_and_problems(
    tmp_path: Path, capsys
) -> None:
    cache_dir = sample_cache(tmp_path / "cache", star_chart=True)
    assert catalog_report.main(["--cache-dir", str(cache_dir)]) == 0
    output = capsys.readouterr().out
    assert "intrinsic: 9" in output
    assert "junction: 1" in output
    assert "node: 44" in output
    assert "nodes and Junctions: 1050 points (reviewed maximum: 29569)" in output
    assert "MASTERY SOURCE problems (would block a build): 1" in output
    assert "add up to 1050 points" in output


def test_report_fails_without_star_chart_sources(tmp_path: Path, capsys) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    report = tmp_path / "report.json"
    code = catalog_report.main(
        ["--cache-dir", str(cache_dir), "--json", str(report)]
    )
    assert code == 1
    assert not report.exists()
    assert "run tools/fetch_sources.py again" in capsys.readouterr().err
