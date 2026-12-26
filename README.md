# Tenno Ledger

Tenno Ledger is a personal, local-first desktop application for tracking
Mastery-bearing equipment in Warframe. It is designed for personal use on
Arch Linux, keeps player progress on the local machine, and does not
require a Warframe account integration or an online backend.

Version 0.1 ships a complete offline tracker: the bundled catalog covers
864 equipment records built from the Digital Extremes Public Export and the
Warframe Wiki, personal progress lives in a local SQLite database with
migrations, backups, and JSON export/restore. The application makes no
network requests at runtime.

The catalog build is fail-closed: every source record must either become a
catalog item or carry a reviewed disposition with evidence. Known v0.1
coverage gaps (Grimoire, Mandonel) are declared in the data contract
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

## Using the interface

- **Dashboard** shows tracked equipment Mastery, progress per category, and the
  items closest to being mastered.
- **Catalog** shows the items as a grid of cards or as a list. The sidebar picks
  a category; the search box, the state buttons, and the Show and Sort boxes
  narrow it down.
- Selecting an item opens it in the side panel. Edits are saved at once, and
  **Edit → Undo** takes them back. Selecting several items with Ctrl or Shift
  offers the same actions for all of them.
- **Settings** switches between the dark and light theme, and exports or restores
  personal progress.

Shortcuts: Ctrl+F searches, Ctrl+M marks the selection as mastered, Ctrl+Z
undoes, Ctrl+1 and Ctrl+2 switch between Dashboard and Catalog.

## Import a Warframe profile

Instead of entering every item by hand, you can import the ranks from your
public Warframe profile. The application only reads a file you saved.

1. Log in to [warframe.com](https://www.warframe.com), open the browser's
   developer tools (F12), and find the `user_id` value inside the `user-info`
   cookie. Copy only that value: other cookies can contain your login session.
2. Open this address once, with your ID at the end:
   `https://api.warframe.com/cdn/getProfileViewingData.php?playerId=`.
   Consoles use another host, for example `api-ps4.warframe.com`. Do not reload
   it repeatedly: too many requests can temporarily block your IP address.
3. Save the page as JSON or as "HTML only".
4. In Tenno Ledger choose **File → Import Warframe profile…**, check the
   preview, and confirm.

An import only raises ranks and creates a database backup first. It does not
change which items you own, because the profile does not contain that. Items
that need gilding are assumed to be gilded.

The saved page contains your account ID, display name, and clan: do not share
it, and delete it when you no longer need it.

To undo an import, close the application and replace `data.db` with the backup
shown after the import. Settings lists both folders.

## Catalog development workflow

The catalog is produced by developer tooling that is never part of the
application runtime:

```bash
python tools/fetch_sources.py                     # retrieve into build/sources
python tools/catalog_report.py --json build/catalog-report.json
python tools/build_catalog.py --sources build/sources
```

`fetch_sources.py` and `fetch_images.py` are the only components that contact
live services;
`catalog_report.py` reports every record that would be discarded;
`build_catalog.py` validates the complete candidate before replacing the
bundled snapshot. `--fixtures` builds the small demo catalog used by the
offline tests. Normal `pytest` runs never contact the network.

Item images are optional. The application shows a placeholder until this tool
downloads the official ones (about 43 MB, stored as about 8 MB):

```bash
python tools/fetch_images.py
```

The images are game artwork that belongs to Digital Extremes. They are written to
`tenno_ledger/resources/item-images/`, which git ignores.

## Planned stack

- Python 3.14 or newer
- PySide6 / Qt 6
- Python's `sqlite3` module and SQLite
- Requests for the catalog builder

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

Personal progress remains in the local SQLite database and is never sent to catalog sources. The application performs no runtime network requests. The development catalog builder retrieves public game and Wiki data to produce the bundled snapshot.

Tenno Ledger is an unofficial personal project and is not affiliated with or endorsed by Digital Extremes. Warframe names, game data, and assets belong to their respective owners. Source provenance and attribution must remain attached to generated catalog data, even while public distribution is out of scope.
