# Arena Stat Tracker

A private stat tracker for your own Magic: The Gathering Arena games, for Windows.

It reads the log file Arena writes on your PC (`Player.log`), keeps every game you play in a
local database, and shows your stats in a dashboard page: record, rank by day, play vs draw,
each deck and every version of it, matchups, land luck (flood and screw against a fair
shuffle), and how often you face each meta deck. Standard Bo1, Bo3 and every other format are kept
separate; opponent decks are named in Standard only.

## What it does and doesn't do

- **Reads only Arena's own log file.** It never touches the Arena client, its memory or its
  network traffic, and it never plays or clicks for you.
- **Your games stay on your PC** unless you turn on sharing (below). Everything is saved
  under `%LOCALAPPDATA%\ArenaStatTracker` (or `ARENA_STATS_DATA_DIR`). There is no account and no telemetry.
- **Optional sharing for the shuffle study, off by default.** The Sharing... button explains
  what would be sent and shows an example before you decide. If you turn it on, each finished
  game is sent without your Arena name, account id, opponent names, deck names or Arena's match
  ids: just the cards, hands, draws, result, queue, rank, turns and start time, grouped under a
  random id made for your install. Turn it off at any time, or "Turn off and delete" to ask for
  everything you sent to be deleted. Code: [arena_stat_tracker/tracker/share.py](arena_stat_tracker/tracker/share.py).
  Full details: [privacy note](docs/privacy.md).
- **Other web requests:** the "Update meta" button downloads public Standard deck lists from
  MTGGoldfish so the Meta section can name the decks you faced. Copies installed from this
  page's older installers also look here once a day for a newer version (a plain request that
  sends nothing about you).
- No live play advice. The optional **Deck guess** switch (off by default) opens a small
  always-on-top window that shows the opponent's likely deck during a game, worked out on your
  PC from the cards they've shown and the public Standard meta (click Update meta once first). The
  Microsoft Store version doesn't have it.

## Requirements

- Windows 10 or 11, 64-bit. No admin rights needed; installs for your user only.
- Magic: The Gathering Arena with **Detailed Logs** turned on (Arena: Options > Account > Detailed Logs
  (Plugin Support)). The app tells you if it's off.
- About 12 MB to download and about 40 MB installed. Python is bundled.

## Install

Get it from the [Microsoft Store](https://apps.microsoft.com/detail/9PC348ZS0TJR). The Store
installs it and keeps it up to date.

Older versions could be downloaded here as an installer (called MTGBot Tracker up to version
0.6.4). Those copies no longer get updates: install the Store version instead. On its first start
it copies the stats the older version saved in its usual folder.

The full source is here, and the Store package is built from it by the
[GitHub Actions workflow](.github/workflows/installer.yml).

## Use

Start **Arena Stat Tracker**. It watches Arena's log while it runs (optionally from Windows
startup) and rebuilds the dashboard after each game. Buttons: Open my stats, Read past games
(imports what's still in Arena's logs), Update meta, Data folder, Sharing..., Deck guess
(not in the Microsoft Store version)

## Updates

The Microsoft Store updates the app. Your games and settings are kept.

## From source

```
pip install -e .[dev]
python -m pytest -q
arena-tracker              # the app
arena-dashboard --update   # build the dashboard page from your logs
arena-history              # match history in the terminal (also: decks, rank, matchups)
```

Other commands: `arena-log` (log reader), `arena-shuffle` (shuffle and land-luck checks),
`arena-recap` (daily/weekly recap), `arena-deck` (opponent deck guesser, off unless asked),
`arena-accuracy` / `arena-decks`. Details in [docs/tracker.md](docs/tracker.md).

## Building the app

`packaging\build.ps1` builds the app with PyInstaller (bootloader compiled from source, no
UPX) and a test installer with Inno Setup; `packaging\build_msix.ps1` then makes the Microsoft
Store package. GitHub runs both on every change. The version number lives in one place,
`arena_stat_tracker/__init__.py` (`__version__`), and each Store update needs a higher one.

Arena Stat Tracker is unofficial Fan Content permitted under the Fan Content Policy. Not
approved/endorsed by Wizards. Portions of the materials used are property of Wizards of the
Coast. ©Wizards of the Coast LLC.
