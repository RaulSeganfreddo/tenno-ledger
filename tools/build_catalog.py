"""Build the bundled normalized catalog snapshot.

Two input modes:

- ``--fixtures`` (default) builds from the small checked-in source
  fixtures; this is the mode used while developing the pipeline and by
  the repository's offline tests.
- ``--sources DIR`` builds from a developer source cache created by
  ``tools/fetch_sources.py``; this is the mode that produces the real
  catalog.

The builder validates the complete candidate before writing. It exits
non-zero without replacing its last valid output when normalization or
validation fails.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import (
    ExcludedDisposition,
    ExcludedRecord,
    NormalizationError,
    apply_aliases,
    component_family,
    dedupe_de_records,
    dedupe_wiki_records,
    disposition_for,
    is_excluded,
    match_records,
    normalize_item,
)
from tenno_ledger.data.overrides import load_overrides
from tenno_ledger.data.source_cache import SourceCacheError
from tenno_ledger.data.source_cache import load_records as load_cached_records
from tenno_ledger.models import CatalogItem
from tenno_ledger.snapshot import build_snapshot, serialize, validate_snapshot

FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "raw"
DEFAULT_CACHE_DIR = PROJECT_ROOT / "build" / "sources"
OUTPUT_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-v1.json"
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
    """Return (de_records, wiki_records, source_metadata, label)."""
    if args.sources is not None:
        cached = load_cached_records(args.sources)
        return (
            list(cached.de_records),
            list(cached.wiki_records),
            cached.sources,
            f"source cache {args.sources}",
        )
    fixture_de, fixture_wiki = load_records(FIXTURES_DIR)
    return (
        list(fixture_de),
        list(fixture_wiki),
        load_source_metadata(FIXTURES_DIR),
        f"fixtures {FIXTURES_DIR}",
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        de_raw, wiki_raw, sources, label = load_inputs(args)
    except SourceCacheError as exc:
        print(f"source cache error: {exc}", file=sys.stderr)
        return 1
    dedupe = dedupe_de_records(de_raw)
    if dedupe.conflicts:
        for first, second in dedupe.conflicts:
            print(
                f"duplicate DE record conflict for {first.unique_name}: "
                f"{first.name!r} vs {second.name!r}",
                file=sys.stderr,
            )
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    de_records = list(dedupe.kept)
    overrides = load_overrides(OVERRIDES_PATH)
    wiki_records = apply_aliases(de_records, wiki_raw, overrides.aliases)
    wiki_records, wiki_duplicates = dedupe_wiki_records(wiki_records)
    mr_overrides = {
        override.item_id: override.mastery_requirement
        for override in overrides.mastery_requirement_overrides
    }
    out_of_scope = [record for record in de_records if is_excluded(record) is not None]
    in_scope = [record for record in de_records if is_excluded(record) is None]
    try:
        match = match_records(in_scope, wiki_records)
    except NormalizationError as exc:
        print(f"matching failed: {exc}", file=sys.stderr)
        return 1

    items: list[CatalogItem] = []
    excluded_count = len(out_of_scope)
    uncounted_count = 0
    unclassified: list[str] = []

    def build(de, wiki) -> bool:
        nonlocal uncounted_count
        try:
            item = normalize_item(
                de,
                wiki,
                mastery_requirement_overrides=mr_overrides,
                overrides=overrides,
            )
        except ExcludedRecord:
            return False
        except NormalizationError as exc:
            print(
                f"normalization failed for {de.unique_name}: {exc}",
                file=sys.stderr,
            )
            raise
        items.append(item)
        if not item.is_mastery_counted:
            uncounted_count += 1
        return True

    for de in match.unmatched:
        disposition = disposition_for(de, None, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded_count += 1
            continue
        family = component_family(de, overrides)
        if family is None or family.mastery_component_marker not in de.unique_name:
            unclassified.append(f"{de.name} ({de.unique_name})")
            continue
        try:
            build(de, None)
        except NormalizationError:
            return 1

    for de, wiki in match.items:
        disposition = disposition_for(de, wiki, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded_count += 1
            continue
        try:
            if not build(de, wiki):
                excluded_count += 1
        except NormalizationError:
            return 1

    # Wiki entries that neither match a DE record nor carry a reviewed
    # disposition would silently vanish from the catalog.
    de_names = {record.unique_name for record in de_records}
    for wiki in wiki_records:
        if wiki.internal_name in de_names:
            continue
        if disposition_for(None, wiki, overrides) is None:
            unclassified.append(
                f"wiki-only {wiki.name!r} ({wiki.internal_name})"
            )

    if unclassified:
        print(
            f"{len(unclassified)} records have no reviewed disposition:",
            file=sys.stderr,
        )
        for entry in unclassified:
            print(f"  {entry}", file=sys.stderr)
        print(
            "catalog rejected, no output written; review them with "
            "tools/catalog_report.py and record a disposition",
            file=sys.stderr,
        )
        return 1

    snapshot = build_snapshot(items, sources)
    violations = validate_snapshot(snapshot)
    if violations:
        for violation in violations:
            print(
                f"validation: {violation.rule.value}: {violation.message}",
                file=sys.stderr,
            )
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(serialize(snapshot), encoding="utf-8")
    print(f"wrote {args.output} from {label}")
    print(
        f"items: {len(items)} ({uncounted_count} uncounted), "
        f"matched: {len(match.items)}, excluded: {excluded_count}, "
        f"wiki duplicates dropped: {wiki_duplicates}, "
        f"identical DE repeats dropped: {len(dedupe.identical_duplicates)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
