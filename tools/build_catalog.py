import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.fixtures import load_records, load_source_metadata
from tenno_ledger.data.normalize import (
    NormalizationError,
    apply_aliases,
    dedupe_wiki_records,
    is_excluded,
    match_records,
    normalize_item,
)
from tenno_ledger.data.overrides import load_overrides
from tenno_ledger.snapshot import build_snapshot, serialize, validate_snapshot

FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "raw"
OUTPUT_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-v1.json"
OVERRIDES_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"


def main() -> int:
    de_records, wiki_records = load_records(FIXTURES_DIR)
    overrides = load_overrides(OVERRIDES_PATH)
    wiki_records = apply_aliases(de_records, wiki_records, overrides.aliases)
    wiki_records, _ = dedupe_wiki_records(wiki_records)
    mr_overrides = {
        item.item_id: item.mastery_requirement
        for item in overrides.mastery_requirement_overrides
    }
    excluded = sum(1 for de in de_records if is_excluded(de) is not None)
    in_scope = [de for de in de_records if is_excluded(de) is None]
    try:
        match = match_records(in_scope, wiki_records)
    except NormalizationError as exc:
        print(f"matching failed: {exc}", file=sys.stderr)
        return 1
    items = []
    for de, wiki in match.items:
        try:
            items.append(
                normalize_item(
                    de, wiki, mastery_requirement_overrides=mr_overrides
                )
            )
        except NormalizationError as exc:
            print(f"normalization failed for {de.unique_name}: {exc}", file=sys.stderr)
            return 1
    sources = load_source_metadata(FIXTURES_DIR)
    snapshot = build_snapshot(items, sources)
    violations = validate_snapshot(snapshot)
    if violations:
        for violation in violations:
            print(f"validation: {violation.rule.value}: {violation.message}", file=sys.stderr)
        print("catalog rejected, no output written", file=sys.stderr)
        return 1
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(serialize(snapshot), encoding="utf-8")
    print(f"wrote {OUTPUT_PATH}")
    print(f"matched: {len(match.items)}, unmatched: {len(match.unmatched)}, excluded: {excluded}")
    for de in match.unmatched:
        print(f"  unmatched: {de.unique_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
