"""Tests for the developer source cache."""

import json
from pathlib import Path

import pytest

from tenno_ledger.data import source_cache
from tenno_ledger.data.source_cache import (
    DE_SOURCE_NAME,
    KIND_DE_INDEX,
    KIND_DE_MANIFEST,
    KIND_WIKI_MODULE,
    MANIFEST_NAME,
    WIKI_SOURCE_NAME,
    CachedSource,
    SourceCacheError,
    load_payload,
    load_records,
    payload_digest,
    read_cache,
    source_metadata,
    write_cache,
)

DE_MANIFEST_PAYLOAD = json.dumps(
    {
        "ExportWeapons_en.json": [
            {
                "uniqueName": "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
                "name": "Skana",
                "productCategory": "Melee",
                "masteryReq": 0,
            },
            {
                "uniqueName": "/Lotus/Weapons/Tenno/Rifle/Rifle",
                "name": "Braton",
                "productCategory": "LongGuns",
                "masteryReq": 0,
            },
        ]
    }
).encode("utf-8")

WIKI_LUA_PAYLOAD = """
return {
\tSkana = {
\t\tName = "Skana",
\t\tLink = "Skana",
\t\tClass = "Sword",
\t\tMaxRank = 30,
\t\tMastery = 0,
\t\tInternalName = "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
\t},
\tBraton = {
\t\tName = "Braton",
\t\tLink = "Braton",
\t\tClass = "Rifle",
\t\tSlot = "Primary",
\t\tMaxRank = 30,
\t\tMastery = 0,
\t\tInternalName = "/Lotus/Weapons/Tenno/Rifle/Rifle",
\t},
}
""".encode("utf-8")

INDEX_PAYLOAD = b"\x00fake-lzma-index"


def cached(kind: str, name: str, path: str, payload: bytes, revision: str = "r1"):
    return (
        CachedSource(
            kind=kind,
            name=name,
            url=f"https://example.invalid/{name}",
            revision=revision,
            retrieved_at="2026-09-10T00:00:00Z",
            sha256=payload_digest(payload),
            bytes=len(payload),
            path=path,
        ),
        payload,
    )


def sample_cache(cache_dir: Path) -> Path:
    write_cache(
        cache_dir,
        [
            cached(KIND_DE_INDEX, "index_en.txt.lzma", "de/index_en.txt.lzma", INDEX_PAYLOAD),
            cached(
                KIND_DE_MANIFEST,
                "ExportWeapons_en",
                "de/ExportWeapons_en.json",
                DE_MANIFEST_PAYLOAD,
                revision="00_abc",
            ),
            cached(
                KIND_WIKI_MODULE,
                "Module:Weapons/data/melee",
                "wiki/Module_Weapons_data_melee.lua",
                WIKI_LUA_PAYLOAD,
                revision="2803537",
            ),
        ],
    )
    return cache_dir


def test_round_trip_manifest(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    sources = read_cache(cache_dir)
    # Entries are stored in a deterministic path order.
    assert [source.path for source in sources] == [
        "de/ExportWeapons_en.json",
        "de/index_en.txt.lzma",
        "wiki/Module_Weapons_data_melee.lua",
    ]
    assert {source.kind for source in sources} == {
        KIND_DE_INDEX,
        KIND_DE_MANIFEST,
        KIND_WIKI_MODULE,
    }
    assert (cache_dir / MANIFEST_NAME).is_file()
    written = json.loads((cache_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert written["schema_version"] == 1
    assert written["sources"][0]["path"] == "de/ExportWeapons_en.json"


def test_load_records_parses_de_and_wiki_payloads(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    records = load_records(cache_dir)
    assert [record.name for record in records.de_records] == ["Skana", "Braton"]
    assert [record.internal_name for record in records.wiki_records] == [
        "/Lotus/Weapons/Tenno/Melee/LongSword/LongSword",
        "/Lotus/Weapons/Tenno/Rifle/Rifle",
    ]
    assert records.wiki_records[0].max_rank == 30
    names = {source.name for source in records.sources}
    assert names == {DE_SOURCE_NAME, WIKI_SOURCE_NAME}


def test_source_metadata_is_deterministic_and_informative(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    sources = read_cache(cache_dir)
    first = source_metadata(sources)
    assert first == source_metadata(tuple(reversed(sources)))
    de_metadata, wiki_metadata = first
    assert de_metadata.revision == "00_abc"
    assert de_metadata.url.endswith("index_en.txt.lzma")
    assert wiki_metadata.revision == "2803537"
    assert len(de_metadata.sha256) == 64
    assert len(wiki_metadata.sha256) == 64


def test_corrupted_payload_is_detected(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    (cache_dir / "wiki" / "Module_Weapons_data_melee.lua").write_bytes(b"tampered")
    with pytest.raises(SourceCacheError, match="bytes|digest"):
        load_records(cache_dir)


def test_missing_cache_reports_the_fetch_command(tmp_path: Path) -> None:
    with pytest.raises(SourceCacheError, match="fetch_sources"):
        read_cache(tmp_path / "absent")


def test_manifest_with_escaping_path_is_refused(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    manifest = json.loads((cache_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    manifest["sources"][0]["path"] = "../outside.json"
    (cache_dir / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SourceCacheError, match="inside the cache|escapes"):
        read_cache(cache_dir)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda m: m.pop("schema_version"), "schema_version"),
        (lambda m: m.__setitem__("schema_version", 99), "schema_version"),
        (lambda m: m.__setitem__("sources", []), "no sources"),
        (lambda m: m.__setitem__("sources", [{"kind": "mystery"}]), "kind"),
        (
            lambda m: m["sources"][0].__setitem__("sha256", ""),
            "sha256",
        ),
        (
            lambda m: m["sources"][0].__setitem__("bytes", 0),
            "bytes",
        ),
    ],
)
def test_malformed_manifest_is_refused(tmp_path: Path, mutate, message: str) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    manifest = json.loads((cache_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    mutate(manifest)
    (cache_dir / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SourceCacheError, match=message):
        read_cache(cache_dir)


def test_interrupted_write_leaves_no_manifest(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"

    def exploding():
        yield cached(KIND_DE_INDEX, "index", "de/index", INDEX_PAYLOAD)
        raise RuntimeError("network failure")

    with pytest.raises(RuntimeError):
        write_cache(cache_dir, exploding())
    assert not (cache_dir / MANIFEST_NAME).exists()
    with pytest.raises(SourceCacheError):
        read_cache(cache_dir)


def test_load_payload_returns_exact_bytes(tmp_path: Path) -> None:
    cache_dir = sample_cache(tmp_path / "cache")
    source = next(s for s in read_cache(cache_dir) if s.kind == KIND_WIKI_MODULE)
    assert load_payload(cache_dir, source) == WIKI_LUA_PAYLOAD


def test_write_cache_rejects_a_bad_path_before_writing(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    with pytest.raises(SourceCacheError):
        write_cache(
            cache_dir,
            [
                cached(KIND_DE_MANIFEST, "ok", "de/ok.json", b"{}"),
                cached(KIND_DE_MANIFEST, "bad", "../escape.json", b"{}"),
            ],
        )
    assert not (cache_dir / "de" / "ok.json").exists()
    assert not (cache_dir / MANIFEST_NAME).exists()


def test_write_failure_midway_keeps_the_manifest_and_no_temp_files(
    tmp_path: Path, monkeypatch
) -> None:
    cache_dir = tmp_path / "cache"
    first = cached(KIND_DE_MANIFEST, "first", "de/first.json", b"old-first")
    second = cached(KIND_DE_MANIFEST, "second", "de/second.json", b"old-second")
    write_cache(cache_dir, [first, second])
    assert not list(cache_dir.rglob("*.tmp"))
    manifest_before = (cache_dir / MANIFEST_NAME).read_bytes()

    calls = {"count": 0}
    real_write = source_cache._write_file

    def flaky(target: Path, payload: bytes) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("disk full")
        real_write(target, payload)

    monkeypatch.setattr(source_cache, "_write_file", flaky)
    with pytest.raises(OSError):
        write_cache(cache_dir, [(first[0], b"new-first"), (second[0], b"new-second")])

    assert (cache_dir / MANIFEST_NAME).read_bytes() == manifest_before
    assert not list(cache_dir.rglob("*.tmp"))
    assert read_cache(cache_dir)
    # The payload replaced before the failure no longer matches the old
    # manifest; the digest check fails closed instead of returning it.
    with pytest.raises(SourceCacheError, match="digest"):
        load_payload(cache_dir, first[0])


def test_deeply_nested_manifest_is_reported_as_a_cache_error(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    body = b"[" * 100_000 + b"]" * 100_000
    write_cache(
        cache_dir, [cached(KIND_DE_MANIFEST, "nested", "de/nested.json", body)]
    )
    with pytest.raises(SourceCacheError, match="not valid JSON"):
        load_records(cache_dir)


def test_deeply_nested_cache_manifest_is_a_cache_error(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / source_cache.MANIFEST_NAME).write_text(
        "[" * 100_000 + "]" * 100_000, encoding="utf-8"
    )
    with pytest.raises(SourceCacheError, match="not valid JSON"):
        read_cache(cache_dir)


def test_non_utf8_cache_manifest_is_a_cache_error(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / source_cache.MANIFEST_NAME).write_bytes(b"\xff\xfe{")
    with pytest.raises(SourceCacheError):
        read_cache(cache_dir)
