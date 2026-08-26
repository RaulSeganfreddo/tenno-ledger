import json
from pathlib import Path

from tenno_ledger.data.public_export import DeRecord, parse_record
from tenno_ledger.data.wiki import WikiRecord, parse_extract
from tenno_ledger.snapshot import SourceMetadata

FIXTURE_RETRIEVED_AT = "2026-08-26T00:00:00Z"


def load_records(fixtures_dir: Path) -> tuple[list[DeRecord], list[WikiRecord]]:
    """Load raw fixture files into DE and Wiki records."""
    de_records: list[DeRecord] = []
    wiki_records: list[WikiRecord] = []
    for path in sorted(fixtures_dir.glob("*.json")):
        if path.name.startswith("_") or path.name.startswith("wiki_"):
            continue
        de_records.append(parse_record(json.loads(path.read_text())))
        wiki_path = fixtures_dir / f"wiki_{path.stem}.json"
        if wiki_path.exists():
            wiki_records.append(parse_extract(json.loads(wiki_path.read_text())))
    return de_records, wiki_records


def load_source_metadata(fixtures_dir: Path) -> tuple[SourceMetadata, ...]:
    """Derive source metadata from the fixture manifest digests and revisions."""
    manifests = json.loads((fixtures_dir / "_manifests.json").read_text())
    wiki_revision = _latest_wiki_revision(fixtures_dir)
    return (
        SourceMetadata(
            name="de-public-export",
            url="https://origin.warframe.com/PublicExport/index_en.txt.lzma",
            revision="",
            retrieved_at=FIXTURE_RETRIEVED_AT,
            sha256=manifests["weapons"]["sha256"],
        ),
        SourceMetadata(
            name="warframe-wiki",
            url="https://wiki.warframe.com/api.php",
            revision=wiki_revision,
            retrieved_at=FIXTURE_RETRIEVED_AT,
            sha256="",
        ),
    )


def _latest_wiki_revision(fixtures_dir: Path) -> str:
    revisions: list[int] = []
    for path in sorted(fixtures_dir.glob("wiki_*.json")):
        revision = json.loads(path.read_text()).get("revision_id")
        if revision is not None:
            revisions.append(int(revision))
    return str(max(revisions)) if revisions else ""
