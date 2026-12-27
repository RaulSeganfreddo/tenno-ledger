"""Developer source cache: raw retrieval payloads plus provenance.

The cache is developer tooling input, never application data. It stores
the exact bytes retrieved from the Digital Extremes Public Export and the
Warframe Wiki modules together with the revision, timestamp, and digest
needed to rebuild a catalog offline.

Layout:

```text
<cache_dir>/
├── sources.json              provenance manifest (written last)
├── de/index_en.txt.lzma
├── de/ExportWeapons_en.json
└── wiki/Module_Weapons_data_primary.lua
```

Payloads are untrusted input even though a developer tool wrote them:
paths are confined to the cache directory and every digest is verified
before the bytes are parsed.
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tenno_ledger.data.public_export import (
    DeRecord,
    RegionRecord,
    parse_record,
    parse_region,
)
from tenno_ledger.data.wiki import (
    MissionModuleError,
    MissionRecord,
    WikiRecord,
    parse_missions,
    parse_module,
)
from tenno_ledger.jsonutil import (
    JsonShapeError,
    optional_str,
    require_int,
    require_list,
    require_str,
)
from tenno_ledger.snapshot import SourceMetadata

CACHE_SCHEMA_VERSION = 1
MANIFEST_NAME = "sources.json"

KIND_DE_INDEX = "de-index"
KIND_DE_MANIFEST = "de-manifest"
KIND_WIKI_MODULE = "wiki-module"

DE_SOURCE_NAME = "de-public-export"
WIKI_SOURCE_NAME = "warframe-wiki"

# Star Chart sources. Their records look like equipment records to the
# equipment parsers, so they are routed to their own by name.
REGIONS_MANIFEST = "ExportRegions_en"
MISSIONS_MODULE = "Module:Missions/data"


class SourceCacheError(Exception):
    """The source cache is missing, corrupt, or malformed."""


@dataclass(frozen=True)
class CachedSource:
    """One retrieved payload and the provenance that identifies it."""

    kind: str
    name: str
    url: str
    revision: str
    retrieved_at: str
    sha256: str
    bytes: int
    path: str


@dataclass(frozen=True)
class CachedRecords:
    """Parsed source records plus the snapshot source metadata."""

    de_records: tuple[DeRecord, ...]
    wiki_records: tuple[WikiRecord, ...]
    sources: tuple[SourceMetadata, ...]
    # None when the cache does not hold the source at all.
    regions: tuple[RegionRecord, ...] | None = None
    missions: tuple[MissionRecord, ...] | None = None

    def star_chart(
        self,
    ) -> tuple[tuple[RegionRecord, ...], tuple[MissionRecord, ...]]:
        """Return (regions, missions), or name what the cache lacks."""
        missing = [
            name
            for name, records in (
                (REGIONS_MANIFEST, self.regions),
                (MISSIONS_MODULE, self.missions),
            )
            if records is None
        ]
        if missing:
            raise SourceCacheError(
                f"the source cache has no {' and no '.join(missing)}; "
                "run tools/fetch_sources.py again"
            )
        return self.regions, self.missions


def payload_digest(payload: bytes) -> str:
    """SHA-256 of a payload, as recorded in the cache manifest."""
    return hashlib.sha256(payload).hexdigest()


def write_cache(
    cache_dir: Path,
    payloads: Iterable[tuple[CachedSource, bytes]],
) -> None:
    """Write payloads and then the provenance manifest.

    Every target path is validated before the first write, each payload
    is staged in its target directory and moved into place, and the
    manifest is written last, so a reader never sees a manifest that
    promises payloads that are not there and no partial file survives a
    failure.

    The payload set is still not swapped atomically: a failure after some
    payloads were replaced leaves those files disagreeing with the
    previous manifest. load_payload() detects that with its digest check
    and fails closed instead of returning the wrong bytes.
    """
    cache_dir = Path(cache_dir)
    targets = [
        (_payload_path(cache_dir, source.path), source, payload)
        for source, payload in payloads
    ]
    cache_dir.mkdir(parents=True, exist_ok=True)
    for target, _, payload in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_file(target, payload)
    manifest = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "sources": [
            {
                "kind": source.kind,
                "name": source.name,
                "url": source.url,
                "revision": source.revision,
                "retrieved_at": source.retrieved_at,
                "sha256": source.sha256,
                "bytes": source.bytes,
                "path": source.path,
            }
            for _, source, _ in sorted(targets, key=lambda item: item[1].path)
        ],
    }
    _write_file(
        cache_dir / MANIFEST_NAME,
        (
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode("utf-8"),
    )


def _write_file(target: Path, payload: bytes) -> None:
    """Write one file through a temporary sibling and an atomic replace."""
    temporary = target.with_name(f"{target.name}.tmp")
    try:
        temporary.write_bytes(payload)
        temporary.replace(target)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def read_cache(cache_dir: Path) -> tuple[CachedSource, ...]:
    """Read and validate the cache manifest."""
    cache_dir = Path(cache_dir)
    manifest_path = cache_dir / MANIFEST_NAME
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SourceCacheError(
            f"source cache {manifest_path} is missing or unreadable ({exc}); "
            "run tools/fetch_sources.py first"
        ) from exc
    try:
        payload = json.loads(text)
        if not isinstance(payload, dict):
            raise JsonShapeError("cache manifest root must be an object")
        version = require_int(payload, "schema_version", "cache")
        if version != CACHE_SCHEMA_VERSION:
            raise JsonShapeError(
                f"cache schema_version {version}, expected {CACHE_SCHEMA_VERSION}"
            )
        raw_sources = require_list(payload, "sources", "cache")
        sources = [
            _parse_entry(raw, f"cache.sources[{index}]")
            for index, raw in enumerate(raw_sources)
        ]
    except (json.JSONDecodeError, RecursionError) as exc:
        raise SourceCacheError(
            f"source cache {manifest_path} is not valid JSON ({exc})"
        ) from exc
    except JsonShapeError as exc:
        raise SourceCacheError(f"invalid source cache: {exc}") from exc
    if not sources:
        raise SourceCacheError("source cache contains no sources")
    for source in sources:
        _payload_path(cache_dir, source.path)
    return tuple(sources)


def load_payload(cache_dir: Path, source: CachedSource) -> bytes:
    """Read one payload after verifying its recorded digest."""
    path = _payload_path(cache_dir, source.path)
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise SourceCacheError(
            f"cached payload {source.path} is unreadable ({exc})"
        ) from exc
    if len(payload) != source.bytes:
        raise SourceCacheError(
            f"cached payload {source.path} is {len(payload)} bytes, "
            f"expected {source.bytes}"
        )
    digest = payload_digest(payload)
    if digest != source.sha256:
        raise SourceCacheError(
            f"cached payload {source.path} digest {digest} does not match "
            f"the recorded {source.sha256}"
        )
    return payload


def load_records(cache_dir: Path) -> CachedRecords:
    """Parse every cached payload with the parser its source needs."""
    cache_dir = Path(cache_dir)
    sources = read_cache(cache_dir)
    de_records: list[DeRecord] = []
    wiki_records: list[WikiRecord] = []
    regions: tuple[RegionRecord, ...] | None = None
    missions: tuple[MissionRecord, ...] | None = None
    for source in sources:
        if source.kind == KIND_DE_INDEX:
            continue
        payload = load_payload(cache_dir, source)
        if source.kind == KIND_DE_MANIFEST:
            if source.name == REGIONS_MANIFEST:
                regions = _parse_regions(payload, source)
            else:
                de_records.extend(_parse_de_manifest(payload, source))
        elif source.kind == KIND_WIKI_MODULE:
            if source.name == MISSIONS_MODULE:
                missions = _parse_mission_module(payload, source)
            else:
                wiki_records.extend(parse_module(payload.decode("utf-8")))
        else:
            raise SourceCacheError(
                f"unknown cached source kind {source.kind!r} for {source.name!r}"
            )
    return CachedRecords(
        de_records=tuple(de_records),
        wiki_records=tuple(wiki_records),
        sources=source_metadata(sources),
        regions=regions,
        missions=missions,
    )


def source_metadata(sources: Iterable[CachedSource]) -> tuple[SourceMetadata, ...]:
    """Aggregate cached entries into the snapshot's source metadata.

    One entry describes the Digital Extremes export and one the Wiki, each
    with a deterministic digest over the payload digests it aggregates, so
    the same cache always produces the same snapshot metadata.
    """
    de_entries = [s for s in sources if s.kind in (KIND_DE_INDEX, KIND_DE_MANIFEST)]
    wiki_entries = [s for s in sources if s.kind == KIND_WIKI_MODULE]
    metadata: list[SourceMetadata] = []
    if de_entries:
        index = next(
            (s for s in de_entries if s.kind == KIND_DE_INDEX), de_entries[0]
        )
        manifests = sorted(
            (s for s in de_entries if s.kind == KIND_DE_MANIFEST),
            key=lambda s: s.name,
        )
        metadata.append(
            SourceMetadata(
                name=DE_SOURCE_NAME,
                url=index.url,
                revision=",".join(s.revision for s in manifests),
                retrieved_at=max(s.retrieved_at for s in de_entries),
                sha256=_aggregate_digest(
                    f"{s.name}:{s.sha256}" for s in manifests
                ),
            )
        )
    if wiki_entries:
        ordered = sorted(wiki_entries, key=lambda s: s.name)
        revisions = [
            int(s.revision) for s in ordered if s.revision.isdigit()
        ]
        metadata.append(
            SourceMetadata(
                name=WIKI_SOURCE_NAME,
                url=ordered[0].url,
                revision=str(max(revisions)) if revisions else "",
                retrieved_at=max(s.retrieved_at for s in ordered),
                sha256=_aggregate_digest(
                    f"{s.name}:{s.revision}" for s in ordered
                ),
            )
        )
    return tuple(metadata)


def _aggregate_digest(lines: Iterable[str]) -> str:
    joined = "\n".join(sorted(lines)) + "\n"
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _load_de_manifest(payload: bytes, source: CachedSource) -> dict:
    try:
        data = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise SourceCacheError(
            f"cached manifest {source.name!r} is not valid JSON ({exc})"
        ) from exc
    if not isinstance(data, dict):
        raise SourceCacheError(
            f"cached manifest {source.name!r} must be a JSON object"
        )
    return data


def _parse_de_manifest(payload: bytes, source: CachedSource) -> list[DeRecord]:
    data = _load_de_manifest(payload, source)
    records: list[DeRecord] = []
    for values in data.values():
        if not isinstance(values, list):
            continue
        for raw in values:
            if isinstance(raw, dict) and "uniqueName" in raw and "name" in raw:
                records.append(parse_record(raw))
    return records


def _parse_regions(
    payload: bytes, source: CachedSource
) -> tuple[RegionRecord, ...]:
    entries = _load_de_manifest(payload, source).get("ExportRegions")
    if not isinstance(entries, list) or not entries:
        raise SourceCacheError(
            f"cached manifest {source.name!r} has no ExportRegions list"
        )
    records: list[RegionRecord] = []
    for index, raw in enumerate(entries):
        if not isinstance(raw, dict):
            raise SourceCacheError(
                f"cached manifest {source.name!r}: entry {index} is not an object"
            )
        try:
            records.append(parse_region(raw))
        except JsonShapeError as exc:
            raise SourceCacheError(
                f"cached manifest {source.name!r}: entry {index}: {exc}"
            ) from exc
    return tuple(records)


def _parse_mission_module(
    payload: bytes, source: CachedSource
) -> tuple[MissionRecord, ...]:
    try:
        return tuple(parse_missions(payload.decode("utf-8")))
    except (UnicodeDecodeError, MissionModuleError) as exc:
        raise SourceCacheError(
            f"cached module {source.name!r} cannot be read: {exc}"
        ) from exc


def _parse_entry(raw, ctx: str) -> CachedSource:
    if not isinstance(raw, dict):
        raise JsonShapeError(f"{ctx} must be an object")
    kind = require_str(raw, "kind", ctx)
    if kind not in (KIND_DE_INDEX, KIND_DE_MANIFEST, KIND_WIKI_MODULE):
        raise JsonShapeError(f"{ctx}.kind {kind!r} is not a known source kind")
    size = require_int(raw, "bytes", ctx, minimum=1)
    return CachedSource(
        kind=kind,
        name=require_str(raw, "name", ctx),
        url=optional_str(raw, "url", ctx) or "",
        revision=optional_str(raw, "revision", ctx) or "",
        retrieved_at=require_str(raw, "retrieved_at", ctx),
        sha256=require_str(raw, "sha256", ctx),
        bytes=size,
        path=require_str(raw, "path", ctx),
    )


def _payload_path(cache_dir: Path, relative: str) -> Path:
    """Resolve a payload path, refusing anything outside the cache."""
    if not relative or relative.startswith(("/", "\\")) or ".." in Path(relative).parts:
        raise SourceCacheError(
            f"cached payload path {relative!r} must stay inside the cache directory"
        )
    root = Path(cache_dir).resolve()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise SourceCacheError(
            f"cached payload path {relative!r} escapes the cache directory"
        )
    return candidate
