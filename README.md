# Tenno Ledger

Tenno Ledger is a personal, local-first desktop application (in
development) for tracking Mastery-bearing equipment in Warframe. It is
designed for personal use on Arch Linux, keeps player progress on the
local machine, and does not require a Warframe account integration or an
online backend.

The project is in the v0.1 development stage. A minimal offline desktop
UI runs on the bundled representative catalog with local SQLite
persistence, JSON export/restore, and safe catalog installation. The
full catalog build, broader v0.1 acceptance work, and later releases
remain.

## Product direction

The first release will:

- start offline from a bundled, normalized catalog snapshot;
- track all Mastery-bearing equipment, including rank-40 and modular equipment;
- store the highest rank that has actually awarded Mastery;
- show Mastery earned and remaining within the tracked equipment catalog;
- preserve personal progress across catalog and schema changes;
- export and restore personal progress as JSON.

The first release will not claim to know total account Mastery, distance to the next Mastery Rank, or whether an item is currently obtainable. Those features require non-item Mastery sources and belong to later releases.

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
