# Tenno Ledger

Tenno Ledger is a personal, local-first desktop application for tracking
Mastery-bearing equipment in Warframe. It is designed for personal use on
Arch Linux, keeps player progress on the local machine, and does not
require a Warframe account integration or an online backend.

Version 0.1 ships a complete offline tracker: the bundled catalog covers
848 equipment records built from the Digital Extremes Public Export and the
Warframe Wiki, personal progress lives in a local SQLite database with
migrations, backups, and JSON export/restore, and the Qt interface offers
Dashboard, Catalog, Item Details, and Settings pages. No runtime network
access exists in 0.1.

The catalog build is fail-closed: every source record must either become a
catalog item or carry a reviewed disposition with evidence. Known v0.1
coverage gaps (Plexus, Grimoire, Mandonel) are declared in the data contract
rather than guessed.

## Product direction

Version 0.1:

- starts offline from a bundled, normalized catalog snapshot;
- tracks all Mastery-bearing equipment, including rank-40 and modular equipment;
- stores the highest rank that actually awarded Mastery;
- shows Mastery earned and remaining within the tracked equipment catalog;
- preserves personal progress across catalog and schema changes;
- exports and restores personal progress as JSON.

It does not claim to know total account Mastery, distance to the next
Mastery Rank, or whether an item is currently obtainable. Those features
require non-item Mastery sources and belong to later releases.

## Catalog development workflow

The catalog is produced by developer tooling that is never part of the
application runtime:

```bash
python tools/fetch_sources.py                     # retrieve into build/sources
python tools/catalog_report.py --json build/catalog-report.json
python tools/build_catalog.py --sources build/sources
```

`fetch_sources.py` is the only component that contacts live services;
`catalog_report.py` reports every record that would be discarded;
`build_catalog.py` validates the complete candidate before replacing the
bundled snapshot. `--fixtures` builds the small demo catalog used by the
offline tests. Normal `pytest` runs never contact the network.

## Planned stack

- Python 3.14 or newer
- PySide6 / Qt 6
- Python's `sqlite3` module and SQLite
- Requests for the catalog builder and, from v0.2 onward, manual in-application refreshes

The planned entry point is:

```bash
python -m tenno_ledger
```

## Arch Linux development environment

Install the runtime and development tools from the official repositories. The corresponding package pages are [python](https://archlinux.org/packages/core/x86_64/python/), [pyside6](https://archlinux.org/packages/extra/x86_64/pyside6/), [python-requests](https://archlinux.org/packages/extra/any/python-requests/), [python-pytest](https://archlinux.org/packages/extra/any/python-pytest/), and [python-pytest-qt](https://archlinux.org/packages/extra/any/python-pytest-qt/).

```bash
sudo pacman -S --needed \
  python \
  pyside6 \
  python-requests \
  python-pytest \
  python-pytest-qt \
  python-typing-extensions \
  git
```

The `sqlite` command-line client is optional and is only useful for manual database inspection.

Verify the planned runtime imports with:

```bash
python -c "import PySide6, requests, sqlite3, lzma; print('OK')"
```

## Data and privacy

Personal progress remains in the local SQLite database and is never sent to catalog sources. Version 0.1 performs no runtime network requests. The development catalog builder retrieves public game and Wiki data to produce the bundled snapshot; v0.2 will add an explicit manual refresh action.

Tenno Ledger is an unofficial personal project and is not affiliated with or endorsed by Digital Extremes. Warframe names, game data, and assets belong to their respective owners. Source provenance and attribution must remain attached to generated catalog data, even while public distribution is out of scope.
