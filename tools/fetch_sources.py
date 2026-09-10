"""Retrieve catalog sources into the developer source cache.

Developer tool: this is the only place that contacts live services. It
downloads the Digital Extremes Public Export manifests and the Warframe
Wiki data modules into ``build/sources`` together with their revisions and
digests. Normal test runs never call it; tests use the checked-in
fixtures instead.

Manifests and modules whose source revision is unchanged are reused from
the cache instead of being downloaded again.
"""

import argparse
import lzma
import sys
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.source_cache import (  # noqa: E402
    KIND_DE_INDEX,
    KIND_DE_MANIFEST,
    KIND_WIKI_MODULE,
    CachedSource,
    SourceCacheError,
    load_payload,
    payload_digest,
    read_cache,
    write_cache,
)
from tenno_ledger.timeutil import utc_now  # noqa: E402

DEFAULT_CACHE_DIR = PROJECT_ROOT / "build" / "sources"
INDEX_URL = "https://origin.warframe.com/PublicExport/index_en.txt.lzma"
MANIFEST_BASE = "https://content.warframe.com/PublicExport/Manifest"
WIKI_API = "https://wiki.warframe.com/api.php"
USER_AGENT = "TennoLedger/0.1.0 (development catalog probe)"
TIMEOUT = 120
INDEX_PATH = "de/index_en.txt.lzma"

DEFAULT_MANIFESTS = (
    "ExportWeapons_en",
    "ExportWarframes_en",
    "ExportSentinels_en",
)

DEFAULT_MODULES = (
    "Module:Weapons/data/primary",
    "Module:Weapons/data/secondary",
    "Module:Weapons/data/melee",
    "Module:Weapons/data/archwing",
    "Module:Weapons/data/companion",
    "Module:Weapons/data/railjack",
    "Module:Weapons/data/modular",
    "Module:Weapons/data/misc",
    "Module:Warframes/data",
    "Module:Companions/data",
    "Module:Vehicles/data",
)


def module_path(title: str) -> str:
    """Cache-relative payload path for a wiki module title."""
    safe = title.replace(":", "_").replace("/", "_")
    return f"wiki/{safe}.lua"


def manifest_path(name: str) -> str:
    return f"de/{name}.json"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch catalog sources into the developer cache.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="cache directory (default: build/sources)",
    )
    parser.add_argument(
        "--manifest",
        action="append",
        dest="manifests",
        help="DE manifest to fetch (repeatable; default: the standard trio)",
    )
    parser.add_argument(
        "--module",
        action="append",
        dest="modules",
        help="wiki module title to fetch (repeatable; default: the standard set)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-download every payload even when the revision is unchanged",
    )
    return parser.parse_args(argv)


def get(session: requests.Session, url: str, **params) -> requests.Response:
    response = session.get(
        url,
        params=params or None,
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response


def fetch_index(session: requests.Session) -> tuple[bytes, dict[str, str]]:
    """Return the raw index payload and {manifest file name: hash suffix}."""
    payload = get(session, INDEX_URL).content
    try:
        lines = lzma.decompress(payload).decode("utf-8").splitlines()
    except (lzma.LZMAError, UnicodeDecodeError) as exc:
        raise SystemExit(f"cannot decompress the export index: {exc}") from exc
    index: dict[str, str] = {}
    for line in lines:
        name, _, suffix = line.partition("!")
        if suffix:
            index[name] = suffix
    return payload, index


def fetch_wiki_revisions(
    session: requests.Session, titles: list[str]
) -> dict[str, str]:
    """Return {title: revision id} for the requested modules."""
    response = get(
        session,
        WIKI_API,
        action="query",
        prop="revisions",
        rvprop="ids|timestamp",
        titles="|".join(titles),
        format="json",
        formatversion=2,
    )
    revisions: dict[str, str] = {}
    for page in response.json().get("query", {}).get("pages", []):
        title = page.get("title")
        page_revisions = page.get("revisions") or []
        if title and page_revisions:
            revisions[title] = str(page_revisions[0].get("revid", ""))
    return revisions


def fetch_wiki_content(session: requests.Session, title: str) -> bytes:
    response = get(
        session,
        WIKI_API,
        action="parse",
        page=title,
        prop="wikitext",
        format="json",
        formatversion=2,
    )
    try:
        content = response.json()["parse"]["wikitext"]
    except (KeyError, TypeError) as exc:
        raise SystemExit(f"unexpected wiki response for {title!r}: {exc}") from exc
    if isinstance(content, dict):
        content = content.get("*", "")
    return content.encode("utf-8")


def read_previous_cache(cache_dir: Path) -> dict[str, CachedSource]:
    try:
        return {source.path: source for source in read_cache(cache_dir)}
    except SourceCacheError:
        return {}


def reuse(
    cache_dir: Path,
    previous: dict[str, CachedSource],
    path: str,
    revision: str,
    force: bool,
) -> tuple[CachedSource, bytes] | None:
    """Return the cached entry and payload when its revision still matches."""
    if force or not revision:
        return None
    entry = previous.get(path)
    if entry is None or entry.revision != revision:
        return None
    try:
        return entry, load_payload(cache_dir, entry)
    except SourceCacheError:
        return None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cache_dir: Path = args.cache_dir
    manifests = tuple(args.manifests or DEFAULT_MANIFESTS)
    modules = tuple(args.modules or DEFAULT_MODULES)
    previous = read_previous_cache(cache_dir)
    now = utc_now()
    resolved: list[tuple[CachedSource, bytes]] = []
    reused = 0

    with requests.Session() as session:
        index_payload, index = fetch_index(session)
        resolved.append(
            (
                CachedSource(
                    kind=KIND_DE_INDEX,
                    name="index_en.txt.lzma",
                    url=INDEX_URL,
                    revision=payload_digest(index_payload)[:12],
                    retrieved_at=now,
                    sha256=payload_digest(index_payload),
                    bytes=len(index_payload),
                    path=INDEX_PATH,
                ),
                index_payload,
            )
        )
        print(f"index: {len(index)} manifests, {len(index_payload)} bytes")

        for name in manifests:
            suffix = index.get(f"{name}.json")
            if suffix is None:
                raise SystemExit(f"manifest {name!r} is not in the export index")
            path = manifest_path(name)
            cached = reuse(cache_dir, previous, path, suffix, args.force)
            if cached is not None:
                resolved.append(cached)
                reused += 1
                print(f"reused {name}: revision {suffix} unchanged")
                continue
            url = f"{MANIFEST_BASE}/{name}.json!{suffix}"
            payload = get(session, url).content
            resolved.append(
                (
                    CachedSource(
                        kind=KIND_DE_MANIFEST,
                        name=name,
                        url=url,
                        revision=suffix,
                        retrieved_at=now,
                        sha256=payload_digest(payload),
                        bytes=len(payload),
                        path=path,
                    ),
                    payload,
                )
            )
            print(f"fetched {name}: {len(payload)} bytes")

        revisions = fetch_wiki_revisions(session, list(modules))
        for title in modules:
            path = module_path(title)
            revision = revisions.get(title, "")
            cached = reuse(cache_dir, previous, path, revision, args.force)
            if cached is not None:
                resolved.append(cached)
                reused += 1
                print(f"reused {title}: revision {revision} unchanged")
                continue
            payload = fetch_wiki_content(session, title)
            resolved.append(
                (
                    CachedSource(
                        kind=KIND_WIKI_MODULE,
                        name=title,
                        url=WIKI_API,
                        revision=revision,
                        retrieved_at=now,
                        sha256=payload_digest(payload),
                        bytes=len(payload),
                        path=path,
                    ),
                    payload,
                )
            )
            print(f"fetched {title}: revision {revision}, {len(payload)} bytes")

    write_cache(cache_dir, resolved)
    print(
        f"cache written to {cache_dir}: {len(resolved) - reused} fetched, "
        f"{reused} reused, {len(resolved)} entries"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
