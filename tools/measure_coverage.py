import json
import lzma
import sys
from collections import Counter
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tenno_ledger.data.normalize import (
    NormalizationError,
    apply_aliases,
    dedupe_wiki_records,
    is_excluded,
    match_records,
    normalize_item,
)
from tenno_ledger.data.overrides import load_overrides
from tenno_ledger.data.public_export import parse_record
from tenno_ledger.data.wiki import parse_module

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OVERRIDES_PATH = PROJECT_ROOT / "tenno_ledger" / "resources" / "catalog-overrides.json"

USER_AGENT = "TennoLedger/0.0.0 (development catalog probe)"
INDEX_URL = "https://origin.warframe.com/PublicExport/index_en.txt.lzma"
CONTENT_BASE = "https://content.warframe.com/PublicExport/Manifest"
WIKI_API = "https://wiki.warframe.com/api.php"
SCRATCH = Path("/tmp/opencode/wf-export")

DE_MANIFESTS = [
    "ExportWeapons_en",
    "ExportWarframes_en",
    "ExportSentinels_en",
]

WIKI_MODULES = [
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
]


def fetch_de_manifests(scratch: Path) -> list[dict]:
    response = requests.get(INDEX_URL, timeout=30, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    index_lines = lzma.decompress(response.content).decode().splitlines()
    records: list[dict] = []
    for name in DE_MANIFESTS:
        line = next(line for line in index_lines if line.startswith(f"{name}.json!"))
        url = f"{CONTENT_BASE}/{line}"
        manifest = requests.get(url, timeout=120, headers={"User-Agent": USER_AGENT})
        manifest.raise_for_status()
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / line.replace("!", "@")).write_bytes(manifest.content)
        data = json.loads(manifest.content)
        for values in data.values():
            for record in values:
                if "uniqueName" in record:
                    records.append(record)
        print(f"fetched {name}: {len(data)} top-level lists", file=sys.stderr)
    return records


def fetch_wiki_modules() -> dict[str, str]:
    contents: dict[str, str] = {}
    for title in WIKI_MODULES:
        response = requests.get(
            WIKI_API,
            params={
                "action": "parse",
                "page": title,
                "prop": "wikitext",
                "format": "json",
                "formatversion": 2,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=120,
        )
        response.raise_for_status()
        content = response.json()["parse"]["wikitext"]
        if isinstance(content, dict):
            content = content.get("*", "")
        contents[title] = content
        print(f"fetched {title}: {len(content)} chars", file=sys.stderr)
    return contents


def main() -> int:
    overrides = load_overrides(OVERRIDES_PATH)
    de_records = [parse_record(raw) for raw in fetch_de_manifests(SCRATCH)]
    excluded: list = []
    in_scope: list = []
    for de in de_records:
        if is_excluded(de) is not None:
            excluded.append(de)
        else:
            in_scope.append(de)
    wiki_modules = fetch_wiki_modules()
    wiki_records: list = []
    for lua in wiki_modules.values():
        wiki_records.extend(parse_module(lua))
    wiki_records = apply_aliases(de_records, wiki_records, overrides.aliases)
    wiki_records, wiki_duplicates = dedupe_wiki_records(wiki_records)
    mr_overrides = {
        item.item_id: item.mastery_requirement
        for item in overrides.mastery_requirement_overrides
    }

    print(f"\nDE records: {len(de_records)}")
    print(f"excluded (out of scope): {len(excluded)}")
    excluded_by_category = Counter(de.product_category for de in excluded)
    for category, count in excluded_by_category.most_common():
        print(f"  {category}: {count}")
    print(f"wiki entries with InternalName: {len(wiki_records)}"
          f" ({wiki_duplicates} duplicates dropped)")

    match = match_records(in_scope, wiki_records)
    matched = len(match.items)
    unmatched = match.unmatched
    rate = 100.0 * matched / len(in_scope) if in_scope else 0.0
    print(f"matched: {matched} ({rate:.1f}%)")
    print(f"unmatched: {len(unmatched)}")

    failures: Counter[str] = Counter()
    examples: dict[str, list[str]] = {}
    normalized_ok = 0
    for de, wiki in match.items:
        try:
            normalize_item(de, wiki, mastery_requirement_overrides=mr_overrides)
            normalized_ok += 1
        except NormalizationError as exc:
            kind = type(exc).__name__
            failures[kind] += 1
            examples.setdefault(kind, []).append(de.unique_name)
    print(f"\nnormalization: ok={normalized_ok}, failed={sum(failures.values())}")
    for kind, count in failures.most_common():
        print(f"  {kind}: {count}  (es. {examples[kind][:3]})")

    unmatched_by_category: dict[str, list[str]] = {}
    for de in unmatched:
        unmatched_by_category.setdefault(de.product_category, []).append(
            de.unique_name
        )
    print("\nunmatched per productCategory:")
    for category, names in sorted(
        unmatched_by_category.items(), key=lambda item: -len(item[1])
    ):
        print(f"  {category}: {len(names)}  (es. {names[:2]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
