"""Tests for the developer source fetch tool."""

import importlib.util
from pathlib import Path

from tenno_ledger.data.fetch import (
    DEFAULT_MANIFESTS,
    DEFAULT_MODULES,
    CacheWriteError,
    SourceUnavailableError,
    SyncResult,
)
from tenno_ledger.data.source_cache import (
    KIND_DE_INDEX,
    KIND_DE_MANIFEST,
    KIND_WIKI_MODULE,
    CachedSource,
)

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "fetch_sources", ROOT / "tools" / "fetch_sources.py"
)
fetch_sources = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch_sources)


def cached_source(kind: str, name: str, revision: str, size: int, path: str):
    return CachedSource(
        kind=kind,
        name=name,
        url="https://example.invalid/payload",
        revision=revision,
        retrieved_at="2026-09-10T00:00:00Z",
        sha256="0" * 64,
        bytes=size,
        path=path,
    )


def sample_result() -> SyncResult:
    index = cached_source(
        KIND_DE_INDEX, "index_en.txt.lzma", "abc123", 493, "de/index_en.txt.lzma"
    )
    manifest = cached_source(
        KIND_DE_MANIFEST,
        "ExportWeapons_en",
        "00_abc",
        610189,
        "de/ExportWeapons_en.json",
    )
    module = cached_source(
        KIND_WIKI_MODULE,
        "Module:Weapons/data/melee",
        "2813282",
        466008,
        "wiki/Module_Weapons_data_melee.lua",
    )
    return SyncResult(
        sources=(index, manifest, module),
        reused_paths=frozenset({module.path}),
        index_manifests=16,
        index_bytes=493,
    )


def patch_sync(monkeypatch, behaviour) -> list:
    """Replace sync_sources and record (session, cache_dir, kwargs) calls."""
    calls: list = []

    def fake_sync(session, cache_dir, **kwargs):
        calls.append((session, cache_dir, kwargs))
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour

    monkeypatch.setattr(fetch_sources, "sync_sources", fake_sync)
    return calls


def test_success_prints_the_fetched_and_reused_lines(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    patch_sync(monkeypatch, sample_result())
    assert fetch_sources.main(["--cache-dir", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (
        "index: 16 manifests, 493 bytes\n"
        "fetched ExportWeapons_en: 610189 bytes\n"
        "reused Module:Weapons/data/melee: revision 2813282 unchanged\n"
        f"cache written to {tmp_path}: 2 fetched, 1 reused, 3 entries\n"
    )


def test_defaults_are_forwarded(tmp_path: Path, monkeypatch) -> None:
    calls = patch_sync(monkeypatch, sample_result())
    assert fetch_sources.main(["--cache-dir", str(tmp_path)]) == 0
    session, cache_dir, kwargs = calls[0]
    assert session is not None
    assert cache_dir == tmp_path
    assert kwargs["manifests"] == DEFAULT_MANIFESTS
    assert kwargs["modules"] == DEFAULT_MODULES
    assert kwargs["force"] is False
    assert kwargs["user_agent"] == fetch_sources.USER_AGENT
    assert kwargs["user_agent"].startswith("TennoLedger/")


def test_flags_are_forwarded(tmp_path: Path, monkeypatch) -> None:
    calls = patch_sync(monkeypatch, sample_result())
    assert (
        fetch_sources.main(
            [
                "--cache-dir",
                str(tmp_path),
                "--manifest",
                "ExportWeapons_en",
                "--manifest",
                "ExportWarframes_en",
                "--module",
                "Module:Weapons/data/melee",
                "--force",
            ]
        )
        == 0
    )
    _, _, kwargs = calls[0]
    assert kwargs["manifests"] == ("ExportWeapons_en", "ExportWarframes_en")
    assert kwargs["modules"] == ("Module:Weapons/data/melee",)
    assert kwargs["force"] is True


def test_fetch_error_is_reported_on_stderr(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    patch_sync(monkeypatch, SourceUnavailableError("boom", 503))
    assert fetch_sources.main(["--cache-dir", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "source fetch failed: boom" in captured.err
    assert "the source cache was not changed" in captured.err


def test_cache_write_error_reports_an_incomplete_cache(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    patch_sync(monkeypatch, CacheWriteError("disk full"))
    assert fetch_sources.main(["--cache-dir", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "source fetch failed: disk full" in captured.err
    assert "may be incomplete" in captured.err


def test_default_sources_include_the_star_chart() -> None:
    assert "ExportRegions_en" in DEFAULT_MANIFESTS
    assert "Module:Missions/data" in DEFAULT_MODULES
