"""Build the bundled normalized catalog snapshot.

Two input modes:

- ``--fixtures`` builds from the small checked-in source
  fixtures; this is the mode used while developing the pipeline and by
  the repository's offline tests.
- ``--sources DIR`` builds from a developer source cache created by
  ``tools/fetch_sources.py``; this is the mode that produces the real
  catalog.

The candidate itself is built by
``tenno_ledger.data.normalize.build_catalog_candidate``. This tool only loads
the inputs, reports failures on stderr, and writes the validated
snapshot. It exits non-zero without replacing its last valid output
when normalization or validation fails.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import (
    DuplicateDeRecordsError,
    MasterySourceError,
    NormalizationError,
    RecordNormalizationError,
    SnapshotValidationError,
    UnclassifiedRecordsError,
    build_catalog_candidate,
)
from tenno_ledger.data.overrides import load_overrides
from tenno_ledger.data.source_cache import SourceCacheError
from tenno_ledger.data.source_cache import load_records as load_cached_records
from tenno_ledger.snapshot import serialize

FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "raw"
DEFAULT_CACHE_DIR = PROJECT_ROOT / "build" / "sources"
OUTPUT_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-v2.json"
OVERRIDES_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the bundled normalized catalog snapshot.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--fixtures",
        action="store_true",
        help="build from the checked-in source fixtures (small demo catalog)",
    )
    source.add_argument(
        "--sources",
        type=Path,
        help="build from a developer source cache directory (real catalog)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help="snapshot output path (default: the bundled resource)",
    )
    return parser.parse_args(argv)


def load_inputs(args: argparse.Namespace):
    """Return (de_records, wiki_records, source_metadata, star_chart, label).

    The fixtures have no Star Chart input. A source cache must have it:
    star_chart() fails instead of building a catalog without nodes.
    """
    if args.sources is not None:
        cached = load_cached_records(args.sources)
        return (
            list(cached.de_records),
            list(cached.wiki_records),
            cached.sources,
            cached.star_chart(),
            f"source cache {args.sources}",
        )
    fixture_de, fixture_wiki = load_records(FIXTURES_DIR)
    return (
        list(fixture_de),
        list(fixture_wiki),
        load_source_metadata(FIXTURES_DIR),
        None,
        f"fixtures {FIXTURES_DIR}",
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        de_records, wiki_records, sources, star_chart, label = load_inputs(args)
    except SourceCacheError as exc:
        print(f"source cache error: {exc}", file=sys.stderr)
        return 1
    overrides = load_overrides(OVERRIDES_PATH)
    try:
        candidate = build_catalog_candidate(
            de_records, wiki_records, overrides, sources, star_chart=star_chart
        )
    except DuplicateDeRecordsError as exc:
        for first, second in exc.conflicts:
            print(
                f"duplicate DE record conflict for {first.unique_name}: "
                f"{first.name!r} vs {second.name!r}",
                file=sys.stderr,
            )
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    except RecordNormalizationError as exc:
        print(
            f"normalization failed for {exc.de_unique_name}: {exc.reason}",
            file=sys.stderr,
        )
        return 1
    except UnclassifiedRecordsError as exc:
        print(
            f"{len(exc.entries)} records have no reviewed disposition:",
            file=sys.stderr,
        )
        for entry in exc.entries:
            print(f"  {entry}", file=sys.stderr)
        print(
            "catalog rejected, no output written; review them with "
            "tools/catalog_report.py and record a disposition",
            file=sys.stderr,
        )
        return 1
    except MasterySourceError as exc:
        for problem in exc.problems:
            print(f"mastery source: {problem}", file=sys.stderr)
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    except SnapshotValidationError as exc:
        for violation in exc.violations:
            print(
                f"validation: {violation.rule.value}: {violation.message}",
                file=sys.stderr,
            )
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    except NormalizationError as exc:
        print(f"catalog candidate failed: {exc}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(serialize(candidate.snapshot), encoding="utf-8")
    print(f"wrote {args.output} from {label}")
    print(
        f"items: {candidate.item_count} ({candidate.uncounted_count} uncounted), "
        f"matched: {candidate.matched_count}, excluded: {candidate.excluded_count}, "
        f"reviewed items: {candidate.reviewed_item_count}, "
        f"wiki duplicates dropped: {candidate.wiki_duplicates_dropped}, "
        f"identical DE repeats dropped: "
        f"{candidate.identical_de_duplicates_dropped}"
    )
    print(
        f"mastery sources: {candidate.node_count} nodes, "
        f"{candidate.junction_count} Junctions, "
        f"{candidate.intrinsic_count} Intrinsics"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
