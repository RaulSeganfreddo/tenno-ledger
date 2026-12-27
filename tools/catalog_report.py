"""Report catalog coverage and every discarded source record.

Reads the developer source cache, runs the same normalization path as the
builder, and reports what would become catalog items and what would be
discarded: out-of-scope records, DE records with no Wiki counterpart,
Wiki entries with no DE record, normalization failures, duplicate
identities, and name-only candidate matches that must never be applied
automatically. It also counts the Star Chart and Intrinsic sources and
lists every problem that would reject them.

This tool never writes a catalog. Use tools/build_catalog.py for that.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.missions import (  # noqa: E402
    build_mastery_sources,
    star_chart_points,
)
from tenno_ledger.data.normalize import (  # noqa: E402
    ExcludedDisposition,
    ExcludedRecord,
    NormalizationError,
    UncountedDisposition,
    apply_aliases,
    can_build_without_wiki,
    dedupe_de_records,
    dedupe_wiki_records,
    disposition_for,
    find_name_only_candidates,
    is_excluded,
    match_records,
    normalize_item,
)
from tenno_ledger.data.overrides import load_overrides  # noqa: E402
from tenno_ledger.data.source_cache import (  # noqa: E402
    SourceCacheError,
    load_records,
)

DEFAULT_CACHE_DIR = PROJECT_ROOT / "build" / "sources"
OVERRIDES_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report catalog coverage and discarded source records.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="source cache directory (default: build/sources)",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="also write the full report as JSON to this path",
    )
    return parser.parse_args(argv)


def _item_entry(item, wiki) -> dict:
    """Report row for one normalized catalog item."""
    return {
        "id": item.id,
        "name": item.name,
        "category": item.category,
        "subcategory": item.subcategory,
        "mastery_kind": item.mastery_policy.kind.value,
        "max_rank": item.mastery_policy.max_rank,
        "points_per_rank": item.mastery_policy.points_per_rank,
        "credit_gate": item.mastery_policy.credit_gate.value,
        "rank_unlock": item.mastery_policy.rank_unlock.value,
        "is_mastery_counted": item.is_mastery_counted,
        "is_modular": item.is_modular,
        "mastery_requirement": item.mastery_requirement,
        "wiki_page": item.wiki_page,
        "wiki_matched": wiki is not None,
    }


def build_report(cache_dir: Path) -> dict:
    records = load_records(cache_dir)
    overrides = load_overrides(OVERRIDES_PATH)
    mastery = build_mastery_sources(*records.star_chart(), overrides)
    maximum = overrides.star_chart_maximum

    dedupe = dedupe_de_records(records.de_records)
    de_records = list(dedupe.kept)
    wiki_records = list(records.wiki_records)
    wiki_records = apply_aliases(de_records, wiki_records, overrides.aliases)
    wiki_records, wiki_duplicates = dedupe_wiki_records(wiki_records)

    out_of_scope = [
        record for record in de_records if is_excluded(record) is not None
    ]
    in_scope = [record for record in de_records if is_excluded(record) is None]
    de_internal_names = {record.unique_name for record in de_records}
    match = match_records(in_scope, wiki_records)
    mr_overrides = {
        override.item_id: override.mastery_requirement
        for override in overrides.mastery_requirement_overrides
    }

    normalized = 0
    failures: list[dict] = []
    categories: Counter[str] = Counter()
    subcategories: Counter[str] = Counter()
    matched_items: list[dict] = []
    uncounted: list[dict] = []
    excluded: list[dict] = []
    unclassified_de: list[dict] = []

    def record_exclusion(de, disposition) -> None:
        excluded.append(
            {
                "unique_name": de.unique_name,
                "name": de.name,
                "reason": disposition.reason,
                "evidence": disposition.evidence,
            }
        )

    seen_unmatched: set[str] = set()
    for de in match.unmatched:
        disposition = disposition_for(de, None, overrides)
        if isinstance(disposition, ExcludedDisposition):
            record_exclusion(de, disposition)
            seen_unmatched.add(de.unique_name)
            continue
        # A reviewed rule can carry an item with no matching wiki entry
        # (the K-Drive boards), so try to build it.
        if not can_build_without_wiki(de, overrides):
            continue
        try:
            item = normalize_item(
                de,
                None,
                mastery_requirement_overrides=mr_overrides,
                overrides=overrides,
            )
        except NormalizationError as exc:
            failures.append(
                {
                    "unique_name": de.unique_name,
                    "name": de.name,
                    "product_category": de.product_category,
                    "error": type(exc).__name__,
                    "message": str(exc),
                }
            )
            seen_unmatched.add(de.unique_name)
            continue
        seen_unmatched.add(de.unique_name)
        normalized += 1
        categories[item.category] += 1
        subcategories[f"{item.category}/{item.subcategory or '-'}"] += 1
        matched_items.append(_item_entry(item, wiki=None))

    for de, wiki in match.items:
        disposition = disposition_for(de, wiki, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded.append(
                {
                    "unique_name": de.unique_name,
                    "name": de.name,
                    "reason": disposition.reason,
                    "evidence": disposition.evidence,
                }
            )
            continue
        try:
            item = normalize_item(
                de,
                wiki,
                mastery_requirement_overrides=mr_overrides,
                overrides=overrides,
            )
        except ExcludedRecord as exc:
            excluded.append(
                {
                    "unique_name": de.unique_name,
                    "name": de.name,
                    "reason": exc.reason,
                    "evidence": exc.evidence,
                }
            )
            continue
        except NormalizationError as exc:
            failures.append(
                {
                    "unique_name": de.unique_name,
                    "name": de.name,
                    "product_category": de.product_category,
                    "error": type(exc).__name__,
                    "message": str(exc),
                }
            )
            continue
        normalized += 1
        if not item.is_mastery_counted:
            reason = (
                disposition.reason
                if isinstance(disposition, UncountedDisposition)
                else "reviewed uncounted disposition"
            )
            uncounted.append(
                {
                    "unique_name": de.unique_name,
                    "name": de.name,
                    "reason": reason,
                    "evidence": getattr(disposition, "evidence", ""),
                }
            )
        categories[item.category] += 1
        subcategories[f"{item.category}/{item.subcategory or '-'}"] += 1
        matched_items.append(_item_entry(item, wiki=wiki))

    wiki_only = [
        wiki for wiki in wiki_records if wiki.internal_name not in de_internal_names
    ]
    unclassified_wiki: list[dict] = []
    for wiki in wiki_only:
        disposition = disposition_for(None, wiki, overrides)
        if isinstance(disposition, ExcludedDisposition):
            excluded.append(
                {
                    "unique_name": wiki.internal_name,
                    "name": wiki.name,
                    "reason": disposition.reason,
                    "evidence": disposition.evidence,
                    "source": "wiki",
                }
            )
        elif isinstance(disposition, UncountedDisposition):
            uncounted.append(
                {
                    "unique_name": wiki.internal_name,
                    "name": wiki.name,
                    "reason": disposition.reason,
                    "evidence": disposition.evidence,
                    "source": "wiki",
                }
            )
        else:
            unclassified_wiki.append(
                {
                    "internal_name": wiki.internal_name,
                    "name": wiki.name,
                    "class": wiki.class_,
                    "type": wiki.type,
                    "slot": wiki.slot,
                    "max_rank": wiki.max_rank,
                }
            )
    name_only = find_name_only_candidates(
        [de for de in match.unmatched if de.unique_name not in seen_unmatched],
        [wiki for wiki in wiki_only if wiki.name],
    )

    excluded_by_category: dict[str, dict] = {}
    for record in out_of_scope:
        bucket = excluded_by_category.setdefault(
            record.product_category or "(none)", {"count": 0, "reason": "", "examples": []}
        )
        bucket["count"] += 1
        bucket["reason"] = is_excluded(record) or ""
        if len(bucket["examples"]) < 5:
            bucket["examples"].append(record.unique_name)

    matched_names = {de.unique_name for de, _ in match.items}
    for de in match.unmatched:
        if de.unique_name in seen_unmatched:
            continue
        unclassified_de.append(
            {
                "unique_name": de.unique_name,
                "name": de.name,
                "product_category": de.product_category,
                "mastery_req": de.mastery_req,
                "max_level_cap": de.max_level_cap,
            }
        )

    return {
        "cache_dir": str(cache_dir),
        "sources": [
            {
                "name": source.name,
                "url": source.url,
                "revision": source.revision,
                "retrieved_at": source.retrieved_at,
                "sha256": source.sha256,
            }
            for source in records.sources
        ],
        "de_records": len(records.de_records),
        "de_identical_duplicates": [
            record.unique_name for record in dedupe.identical_duplicates
        ],
        "de_duplicate_conflicts": [
            {"unique_name": first.unique_name, "first": first.name, "second": second.name}
            for first, second in dedupe.conflicts
        ],
        "mastery_sources": {
            "by_kind": dict(
                sorted(Counter(s.kind.value for s in mastery.sources).items())
            ),
            "without_points": sum(
                1 for s in mastery.sources if not s.points_per_level
            ),
            "star_chart_points": star_chart_points(mastery.sources),
            "reviewed_maximum": maximum.points if maximum else None,
            "problems": list(mastery.problems),
        },
        "wiki_records": len(wiki_records),
        "wiki_duplicates_dropped": wiki_duplicates,
        "out_of_scope": {
            "total": len(out_of_scope),
            "by_category": excluded_by_category,
        },
        "excluded_items": sorted(
            excluded, key=lambda entry: (entry.get("source", "de"), entry["unique_name"])
        ),
        "uncounted_items": sorted(
            uncounted, key=lambda entry: (entry.get("source", "de"), entry["unique_name"])
        ),
        "in_scope": len(in_scope),
        "matched": len(match.items),
        "match_rate": (
            round(100.0 * len(match.items) / len(in_scope), 1) if in_scope else 0.0
        ),
        "normalized": normalized,
        "matched_categories": dict(sorted(categories.items())),
        "matched_subcategories": dict(sorted(subcategories.items())),
        "matched_items": sorted(matched_items, key=lambda item: item["id"]),
        "normalization_failures": sorted(
            failures, key=lambda failure: failure["unique_name"]
        ),
        "unmatched_de": sorted(
            (
                {
                    "unique_name": record.unique_name,
                    "name": record.name,
                    "product_category": record.product_category,
                    "mastery_req": record.mastery_req,
                    "max_level_cap": record.max_level_cap,
                }
                for record in match.unmatched
            ),
            key=lambda entry: entry["unique_name"],
        ),
        "wiki_only": sorted(
            (
                {
                    "internal_name": wiki.internal_name,
                    "name": wiki.name,
                    "class": wiki.class_,
                    "type": wiki.type,
                    "slot": wiki.slot,
                    "max_rank": wiki.max_rank,
                }
                for wiki in wiki_only
            ),
            key=lambda entry: entry["internal_name"],
        ),
        "reviewed_items": [
            {"unique_name": entry.de_external_id, "name": entry.name}
            for entry in overrides.reviewed_items
        ],
        "unclassified_de": unclassified_de,
        "unclassified_wiki": unclassified_wiki,
        "name_only_candidates": [
            {
                "de_unique_name": candidate.de_unique_name,
                "de_name": candidate.de_name,
                "wiki_internal_name": candidate.wiki_internal_name,
                "wiki_name": candidate.wiki_name,
            }
            for candidate in name_only
        ],
    }


def summarize(report: dict) -> None:
    print(f"cache: {report['cache_dir']}")
    for source in report["sources"]:
        print(
            f"  source {source['name']}: revision {source['revision'] or '(none)'}"
        )
    print(f"\nDE records:            {report['de_records']}")
    print(f"  identical repeats:    {len(report['de_identical_duplicates'])}")
    for name in report["de_identical_duplicates"]:
        print(f"    {name}")
    print(f"  duplicate conflicts:  {len(report['de_duplicate_conflicts'])}")
    for conflict in report["de_duplicate_conflicts"]:
        print(f"    {conflict['unique_name']}: {conflict['first']} / {conflict['second']}")
    print(f"  out of scope:         {report['out_of_scope']['total']}")
    for category, bucket in sorted(report["out_of_scope"]["by_category"].items()):
        print(f"    {category}: {bucket['count']} ({bucket['reason']})")
    print(f"  in scope:             {report['in_scope']}")
    print(f"wiki entries:          {report['wiki_records']}"
          f" (+{report['wiki_duplicates_dropped']} duplicates dropped)")
    print(
        f"\nmatched:               {report['matched']} "
        f"({report['match_rate']}% of in-scope DE records)"
    )
    print(f"normalized items:      {report['normalized']}")
    print(f"reviewed items:        {len(report['reviewed_items'])} (in no source)")
    print(f"  uncounted items:     {len(report['uncounted_items'])}")
    uncounted_reasons = Counter(
        entry["reason"] for entry in report["uncounted_items"]
    )
    for reason, count in uncounted_reasons.most_common():
        print(f"    {count:4}  {reason}")
    print(f"  reviewed exclusions: {len(report['excluded_items'])}")
    excluded_reasons = Counter(
        entry["reason"] for entry in report["excluded_items"]
    )
    for reason, count in excluded_reasons.most_common(12):
        print(f"    {count:4}  {reason}")
    if len(excluded_reasons) > 12:
        print(f"    ... {len(excluded_reasons) - 12} more reasons (see JSON)")
    print(f"normalization failures: {len(report['normalization_failures'])}")
    failures_by_kind = Counter(
        failure["error"] for failure in report["normalization_failures"]
    )
    for kind, count in failures_by_kind.most_common():
        print(f"    {kind}: {count}")

    unclassified_de = report["unclassified_de"]
    print(f"\nUNCLASSIFIED DE records (would block a build): {len(unclassified_de)}")
    for entry in unclassified_de[:20]:
        print(
            f"    {entry['product_category'] or '(none)':16} {entry['name'][:30]:30}"
            f" {entry['unique_name']}"
        )
    if len(unclassified_de) > 20:
        print(f"    ... {len(unclassified_de) - 20} more (see JSON)")
    unclassified_wiki = report["unclassified_wiki"]
    print(f"\nUNCLASSIFIED wiki entries (no DE record, no rule): "
          f"{len(unclassified_wiki)}")
    for entry in unclassified_wiki[:20]:
        print(
            f"    {str(entry['class'] or entry['type'] or '(no class)'):18}"
            f" {str(entry['name'])[:32]:32} {entry['internal_name']}"
        )
    if len(unclassified_wiki) > 20:
        print(f"    ... {len(unclassified_wiki) - 20} more (see JSON)")

    print(f"\nname-only candidate matches: {len(report['name_only_candidates'])}")
    for candidate in report["name_only_candidates"][:15]:
        print(
            f"    {candidate['de_name']!r} {candidate['de_unique_name']}"
            f"  <->  {candidate['wiki_name']!r} {candidate['wiki_internal_name']}"
        )
    if len(report["name_only_candidates"]) > 15:
        print(f"    ... {len(report['name_only_candidates']) - 15} more (see JSON)")
    mastery = report["mastery_sources"]
    print("\nmastery sources:")
    for kind, count in mastery["by_kind"].items():
        print(f"    {kind}: {count}")
    print(f"    without points: {mastery['without_points']}")
    print(
        f"    nodes and Junctions: {mastery['star_chart_points']} points "
        f"(reviewed maximum: {mastery['reviewed_maximum']})"
    )
    print(
        "\nMASTERY SOURCE problems (would block a build): "
        f"{len(mastery['problems'])}"
    )
    for problem in mastery["problems"]:
        print(f"    {problem}")

    print("\nmatched items per category:")
    for category, count in sorted(report["matched_categories"].items()):
        print(f"    {category}: {count}")
    print("\nmatched items per category/subcategory:")
    for key, count in sorted(report["matched_subcategories"].items()):
        print(f"    {key}: {count}")
    modular = [
        item for item in report["matched_items"] if item["is_modular"]
    ]
    print(f"\nmodular items counted ({len(modular)}):")
    for item in modular:
        print(
            f"    {item['name'][:34]:34} {item['category']}/{item['subcategory']}"
            f"  max={item['max_rank']} gate={item['credit_gate']}"
            f"  ppr={item['points_per_rank']}"
        )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        report = build_report(args.cache_dir)
    except SourceCacheError as exc:
        print(f"source cache error: {exc}", file=sys.stderr)
        return 1
    summarize(report)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"\nfull report written to {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
