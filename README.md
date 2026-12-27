# Tenno Ledger

An offline desktop tracker for Warframe Mastery. It shows which Warframes,
weapons, and companions you have mastered, which ones are left, and which are
closest to done. Your progress stays on your computer.

![Dashboard with total Mastery, progress per category, and the items closest to being mastered](screenshots/dashboard.png)

![Warframes shown as a grid of cards, with the selected item open in the side panel](screenshots/catalog.png)

*The progress in these screenshots is made up.*

- Covers every kind of equipment that gives Mastery, including rank-40 weapons,
  modular equipment, and the Plexus: 828 items as of December 2026.
- Imports your ranks, Star Chart missions, Junctions, and Intrinsics from a saved
  copy of your Warframe profile.
- Adds them up to your account Mastery and shows how far the next Mastery Rank is,
  and which missions still give Mastery, also on the Steel Path.
- Edits can be undone until you close the application. Progress can be exported
  and restored as JSON.
- Never connects to the internet while it runs. Only the setup tools below do.

Tenno Ledger is an unofficial fan project, not affiliated with or endorsed by
Digital Extremes.

## Install

It is developed and tested on Arch Linux. Other systems with Python 3.14 and
PySide6 may work, but are untested.

```bash
sudo pacman -S --needed python pyside6 qt6-imageformats python-requests git
git clone https://github.com/RaulSeganfreddo/tenno-ledger.git
cd tenno-ledger
```

Build the item catalog. This downloads the current game data and takes a few
seconds:

```bash
python tools/fetch_sources.py
python tools/build_catalog.py --sources build/sources
```

Download the item images. This is optional and takes about 43 MB; without them
the application shows placeholders:

```bash
python tools/fetch_images.py
```

Then start it:

```bash
python -m tenno_ledger
```

### Why the catalog is not included

The catalog contains item names and descriptions written by Digital Extremes,
and data from the Warframe Wiki, which is licensed under
[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). The
license of this project cannot cover either of them, so your copy is built on
your computer from the original sources. The same goes for the item images.

### Update the catalog

When the game adds new equipment, or after updating the application, run
`git pull` and repeat the commands above. A new version can need a catalog in a
new format; until you build it, the installed one stays in use and the
application says at startup that it could not install the new one. Updating never
changes your saved progress.

The build stops if the game data contains something the rules do not recognize,
instead of guessing how much Mastery it gives. An installed catalog keeps
working, but a first installation has to wait until this repository gets a rule
for the new item. If it happens to you, please open an issue with the error.

## Using the interface

- **Dashboard** shows your account Mastery and the distance to the next Mastery
  Rank after an import, tracked equipment Mastery, progress per category, and the
  items closest to being mastered.
- **Catalog** shows the items as a grid of cards or as a list. The sidebar picks
  a category; the search box, the state buttons, and the Show and Sort boxes
  narrow it down.
- Selecting an item opens it in the side panel. Edits are saved at once, and
  **Edit → Undo** takes them back. Selecting several items with Ctrl or Shift
  offers the same actions for all of them.
- **Star Chart** lists the missions, Junctions, and Intrinsics that give Mastery,
  by star system, with a filter for what you still have to do. Between two
  imports you can mark what you have played: tick a mission or Junction, or
  raise the rank of an Intrinsic.
- **Settings** switches between the dark and light theme, and exports or restores
  personal progress.

Shortcuts: Ctrl+F searches, Ctrl+M marks the selection as mastered, Ctrl+Z
undoes, Ctrl+1, Ctrl+2, and Ctrl+3 open Dashboard, Catalog, and Star Chart.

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

It also saves your completed Star Chart missions, Junctions, and Intrinsics. They
appear on the Star Chart page and in the account total on the Dashboard. Exports
include them; restoring an export made by an older version leaves them as they
are.

What you mark by hand is kept apart from what an import reported. Reported
progress cannot be changed by hand, and a mark can be removed or undone. The
next import confirms the marks your profile reports. It lists the other ones and
keeps them, unless you choose to remove them: the saved file may be older than
your mark.

The saved page contains your account ID, display name, and clan: do not share
it, and delete it when you no longer need it.

To undo an import, close the application and replace `data.db` with the backup
shown after the import. Settings lists both folders.

## Limits

- Account Mastery appears only after an import, and is as recent as that import,
  your own edits, and your marks. If the profile holds something the catalog does
  not know, the total is shown as "at least".
- Reaching the points is not reaching the rank: the game also asks for its test.
- It does not know whether an item can currently be obtained.

## Development

The application uses Python, PySide6 (Qt Widgets), and SQLite; Requests is used
only by the tools. To run the tests:

```bash
sudo pacman -S --needed python-pytest python-pytest-qt
python -m pytest
```

The tests never use the network. Two of them check the full catalog and are
skipped until you build it.

| Tool | What it does |
|---|---|
| `tools/fetch_sources.py` | Downloads the Public Export and Wiki data into `build/sources` |
| `tools/catalog_report.py` | Lists every source record that would be left out, and why |
| `tools/build_catalog.py` | Checks the complete catalog, then replaces the installed file |
| `tools/fetch_images.py` | Downloads the official item images |

Exceptions to the general rules are kept in
`tenno_ledger/resources/catalog-overrides.json`, each with a reason and a source.

## License and credits

Copyright (C) 2026 Raul Seganfreddo

The code is released under the [GNU General Public License](LICENSE), version 3
or, at your option, any later version (`GPL-3.0-or-later`). It comes without any
warranty. Releases up to `v0.2.0` were published under the MIT license.

Parts of this project were written with the help of Claude, an AI assistant by
Anthropic.

The license does not cover:

- **Game content.** Warframe, its item names, descriptions, and images belong to
  Digital Extremes. This includes the artwork in the screenshots and the game
  records in `tests/fixtures/raw`. The project is free and non-commercial, as
  the [Warframe content policy](https://www.warframe.com/en/contentpolicy) asks.
- **Wiki data.** Item categories and Mastery data come from the
  [Warframe Wiki](https://wiki.warframe.com) and its contributors, under
  [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). This
  includes the `wiki_*.json` samples in `tests/fixtures/raw`.
