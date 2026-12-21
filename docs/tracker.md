# Game database and match history (`arena-history`)

Phases 1-2 of the personal stat tracker: one SQLite file that holds every game you played, so
later tools (deck and rank tracker, dashboard) read from one place.

- File: `<data dir>\tracker\games.db` (`ARENA_STATS_DATA_DIR`, default `%LOCALAPPDATA%\ArenaStatTracker`).
- Filled from the two histories the other tools already keep: `shuffle\games.json` (hands,
  draws, play/draw, rank, deck name, opponent) and `accuracy\games.json` (deck guesser's call,
  closest meta deck). Each history only writes its own columns, so syncing one never wipes the
  other. The full record from each is kept as JSON in the row too.
- The watcher (`arena-log watch`, or the Arena Stat Tracker app) adds each game as it ends.
- Free and local: no Claude, no web, no account.

## Use

```
arena-history                 # last 25 matches (syncs the saved histories first)
arena-history --update       # read new games from Arena's logs and archived logs first
arena-history --all --deck "Jeskai" --since 2026-12-01 --ranked
arena-history --json          # for scripts
arena-history decks           # record per deck, play/draw split, each deck version and what changed
arena-history rank            # rank by day (start, end, record) and your peak
arena-history matchups --deck "Jeskai"   # your decks against each opponent deck
```

All views count matches (a Bo3 counts once) and use game 1 for play/draw. A deck version is
game 1's exact main deck, so sideboarding doesn't make new versions; changes between versions
use card names from the deck history, else Arena's card database. Arena keeps a day's last
rank only going into a match, so a day's end rank is the next day's starting rank (same
month only, since ranks reset each season), else the rank before its last match (marked `*`).
Opponent decks are the deck guesser's settled call; others show as "Unclear".
Arena copies ("Jeskai Artifacts (3)") count with the original deck, each list as a version;
Arena's default names ("Imported Deck (13)") stay separate.

## Tables

- `games`: one row per game (match id + game number): date, queue, best of, opponent name,
  result, match result, play/draw, mulligans, lands in the opening 7 and in the kept hand,
  turns, rank going in, deck hash and name, closest meta deck, opponent deck (guesser), raw JSON.
- `decks`: one row per exact main deck (`deck_hash` = sorted card ids), so a changed list is a
  new deck version under the same name; first and last time played.
- `matches` (view): games grouped by match, with game wins/losses and game 1 play/draw.


## Dashboard (`arena-dashboard`)

```
arena-dashboard               # build <data dir>\tracker\dashboard.html and open it in your browser
arena-dashboard --update      # read new games from your Arena logs first
arena-dashboard --no-open     # just write the page
```

One self-contained HTML page (no server, no web requests): Overview (record, rank, play vs
draw, land luck, your decks, rank by day, recent matches, top deck's matchups; filter All time /
This week / Ranked only), Match history, Decks (versions and every matchup), Rank, Land luck,
Meta (MTGGoldfish meta share next to how often you faced each deck and your record), Deck guesser (called by their turn 2).
All stats lists every number the tools collect.
Once the page exists, the watcher rebuilds it after each game, and the page reloads itself
every minute, so an open tab stays current.


## Sharing for the shuffle study (optional, off by default)

`arena_stat_tracker/tracker/share.py`, the app's **Sharing...** button. Settings in
`<data dir>\tracker\sharing.json`. When on, the watcher sends finished games from
`shuffle\games.json` after each game (in the background; a failure retries after the next
game). Each game drops `opponent`, `deck_name`, `deck_id`, `source_log`, `notes` and the streak
fields; `match_id` becomes an HMAC code with a random key that stays on the PC. Games are batched
(under 30,000 characters per submission) under a random sharer id. "Turn off and delete" sends a
`delete` request for that id and forgets it only once the request went through. The inbox
address is `INBOX` in share.py (no credentials; the inbox only accepts new entries and the study
screens what arrives): a Google Form whose answers go to a Sheet.
`ARENA_STATS_SHARE_URL` points it at a JSON endpoint for testing.
