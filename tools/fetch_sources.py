"""Retrieve catalog sources into the developer source cache.

Developer command-line front end for ``tenno_ledger.data.fetch``, the
same retrieval module the application's explicit catalog refresh uses.
It downloads the Digital Extremes Public Export manifests and the
Warframe Wiki data modules into ``build/sources`` together with their
revisions and digests. Normal test runs never call it; tests use the
checked-in fixtures instead.

Manifests and modules whose source revision is unchanged are reused from
the cache instead of being downloaded again. Every source is fetched and
validated before the cache is written, so a retrieval or validation
failure leaves the previous cache untouched; a failure during the write
itself is reported as an incomplete cache that can be rebuilt by running
the command again. Use ``--cache-dir`` to work on a copy of the developer
cache.
"""

import argparse
import sys
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.fetch import (  # noqa: E402
    DEFAULT_MANIFESTS,
    DEFAULT_MODULES,
    CacheWriteError,
    FetchError,
    sync_sources,
)
from tenno_ledger.data.source_cache import (  # noqa: E402
    KIND_DE_INDEX,
    KIND_WIKI_MODULE,
)

DEFAULT_CACHE_DIR = PROJECT_ROOT / "build" / "sources"

# Kept in step with tenno_ledger.config.APP_VERSION; importing config
# would pull PySide6 into this command-line tool.
APP_VERSION = "0.1.0"
# Development placeholder for the User-Agent contact the architecture
# requires; the configured contact is wired in with the v0.2 refresh.
DEVELOPMENT_CONTACT = "development contact not configured"
USER_AGENT = f"TennoLedger/{APP_VERSION} ({DEVELOPMENT_CONTACT})"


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
        help=(
            "wiki module title to fetch (repeatable; default: the standard "
            "set); titles must match the Wiki's canonical capitalization"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-download every payload even when the revision is unchanged",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    manifests = tuple(args.manifests or DEFAULT_MANIFESTS)
    modules = tuple(args.modules or DEFAULT_MODULES)
    try:
        with requests.Session() as session:
            result = sync_sources(
                session,
                args.cache_dir,
                user_agent=USER_AGENT,
                manifests=manifests,
                modules=modules,
                force=args.force,
            )
    except CacheWriteError as exc:
        print(f"source fetch failed: {exc}", file=sys.stderr)
        print(
            "the source cache may be incomplete; the command can be run again",
            file=sys.stderr,
        )
        return 1
    except FetchError as exc:
        print(f"source fetch failed: {exc}", file=sys.stderr)
        print("the source cache was not changed", file=sys.stderr)
        return 1
    print(f"index: {result.index_manifests} manifests, {result.index_bytes} bytes")
    for source in result.sources:
        if source.kind == KIND_DE_INDEX:
            continue
        if source.path in result.reused_paths:
            print(f"reused {source.name}: revision {source.revision} unchanged")
        elif source.kind == KIND_WIKI_MODULE:
            print(
                f"fetched {source.name}: revision {source.revision}, "
                f"{source.bytes} bytes"
            )
        else:
            print(f"fetched {source.name}: {source.bytes} bytes")
    print(
        f"cache written to {args.cache_dir}: "
        f"{len(result.sources) - len(result.reused_paths)} fetched, "
        f"{len(result.reused_paths)} reused, {len(result.sources)} entries"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
