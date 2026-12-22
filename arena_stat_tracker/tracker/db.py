"""The game database: one SQLite file that holds every game you played.

It is filled from the two histories the other tools already keep (``shuffle\\games.json``:
hands, draws, rank, play/draw; ``accuracy\\games.json``: deck guesser calls, decisions), and
the watcher adds each game as it ends. Each history only writes its own columns, so either
can be synced on its own without wiping what the other one knows. The full record from each
history is kept as JSON too, so later tools can read everything from here.

Free and local: no Claude, no web, no account.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Iterable, Optional

from .. import paths
from ..gametypes import is_standard

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS games (
    match_id        TEXT NOT NULL,
    game_number     INTEGER NOT NULL,
    started_ms      INTEGER,
    event_id        TEXT DEFAULT '',
    best_of         INTEGER DEFAULT 1,
    ranked          INTEGER DEFAULT 0,
    opponent        TEXT DEFAULT '',
    result          TEXT DEFAULT '',      -- win, loss, draw, unfinished
    match_result    TEXT DEFAULT '',
    on_play         INTEGER,              -- 1 play, 0 draw, NULL unknown
    mulligans       INTEGER,
    opening_lands   INTEGER,              -- lands in the first 7 dealt (-1 unknown)
    kept_lands      INTEGER,              -- lands in the hand kept (-1 unknown)
    turns           INTEGER,
    rank            TEXT DEFAULT '',      -- my constructed rank going in (ranked games)
    deck_hash       TEXT DEFAULT '',      -- this exact main deck (see decks)
    deck_name       TEXT DEFAULT '',      -- Arena's name for my deck
    my_archetype    TEXT DEFAULT '',      -- closest meta deck to my list
    opp_deck        TEXT DEFAULT '',      -- deck guesser's final call
    opp_deck_settled INTEGER DEFAULT 0,
    source_log      TEXT DEFAULT '',
    shuffle_json    TEXT,
    accuracy_json   TEXT,
    updated_ms      INTEGER,
    PRIMARY KEY (match_id, game_number)
);
CREATE INDEX IF NOT EXISTS games_started ON games(started_ms);
CREATE INDEX IF NOT EXISTS games_deck ON games(deck_name);
CREATE TABLE IF NOT EXISTS decks (
    deck_hash       TEXT PRIMARY KEY,
    name            TEXT DEFAULT '',
    arena_deck_id   TEXT DEFAULT '',
    cards_json      TEXT,                 -- {grpId: copies}
    names_json      TEXT,                 -- {card name: copies}, when known
    first_ms        INTEGER,
    last_ms         INTEGER
);
CREATE VIEW IF NOT EXISTS matches AS
    SELECT match_id,
           MIN(started_ms) AS started_ms,
           MAX(event_id) AS event_id,
           MAX(best_of) AS best_of,
           MAX(ranked) AS ranked,
           MAX(opponent) AS opponent,
           MAX(match_result) AS match_result,
           SUM(result = 'win') AS game_wins,
           SUM(result = 'loss') AS game_losses,
           COUNT(*) AS games,
           MAX(rank) AS rank,
           MAX(deck_name) AS deck_name,
           MAX(deck_hash) AS deck_hash,
           MAX(my_archetype) AS my_archetype,
           MAX(CASE WHEN game_number = 1 THEN on_play END) AS on_play_g1,
           MAX(CASE WHEN opp_deck_settled = 1 THEN opp_deck END) AS opp_deck
    FROM games GROUP BY match_id;
"""


def db_path() -> str:
    return os.path.join(paths.data_dir(), "tracker", "games.db")


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    path = path or db_path()
    if path != ":memory:":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.commit()
    return conn


def deck_hash(grp_ids: Iterable[int]) -> str:
    """Same main deck (in any order) -> same short id. A changed list gets a new one."""
    ids = sorted(int(g) for g in grp_ids)
    if not ids:
        return ""
    return hashlib.sha1(",".join(map(str, ids)).encode()).hexdigest()[:12]


def _now() -> int:
    return int(time.time() * 1000)


@dataclass
class SyncResult:
    new: int = 0
    updated: int = 0

    def __str__(self) -> str:
        return f"{self.new} new game(s), {self.updated} updated"


def _keys(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    return {(r[0], r[1]) for r in conn.execute("SELECT match_id, game_number FROM games")}


def sync_shuffle(conn: sqlite3.Connection, recs: Iterable) -> SyncResult:
    """Upsert games from the shuffle history (arena_stat_tracker.shuffle.collect.GameRecord)."""
    have = _keys(conn)
    res = SyncResult()
    now = _now()
    with conn:
        for r in recs:
            key = (r.match_id, r.game_number)
            res.new += key not in have
            res.updated += key in have
            first = r.hands[0] if r.hands else None
            kept = r.hands[-1] if r.hands else None
            dh = deck_hash(r.deck)
            conn.execute("""
                INSERT INTO games (match_id, game_number, started_ms, event_id, best_of, ranked,
                    opponent, result, match_result, on_play, mulligans, opening_lands, kept_lands,
                    turns, rank, deck_hash, deck_name, source_log, shuffle_json, updated_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(match_id, game_number) DO UPDATE SET
                    started_ms = COALESCE(excluded.started_ms, started_ms),
                    event_id = excluded.event_id, best_of = excluded.best_of, ranked = excluded.ranked,
                    opponent = CASE WHEN excluded.opponent != '' THEN excluded.opponent ELSE opponent END,
                    result = excluded.result, match_result = excluded.match_result,
                    on_play = COALESCE(excluded.on_play, on_play),
                    mulligans = excluded.mulligans, opening_lands = excluded.opening_lands,
                    kept_lands = excluded.kept_lands,
                    turns = CASE WHEN excluded.turns > 0 THEN excluded.turns ELSE turns END,
                    rank = CASE WHEN excluded.rank != '' THEN excluded.rank ELSE rank END,
                    deck_hash = excluded.deck_hash,
                    deck_name = CASE WHEN deck_name = '' THEN excluded.deck_name ELSE deck_name END,
                    source_log = excluded.source_log, shuffle_json = excluded.shuffle_json,
                    updated_ms = excluded.updated_ms
            """, (r.match_id, r.game_number, r.started_ms, r.event_id, r.best_of, int(r.ranked),
                  r.opponent, r.result, r.match_result,
                  None if r.on_play is None else int(r.on_play),
                  r.mulligans if r.hands else None,
                  first.lands if first and len(first.cards) == 7 else -1,
                  kept.lands if kept else -1,
                  r.turns, r.rank, dh, r.deck_name, r.source_log,
                  json.dumps(r.to_dict()), now))
            _upsert_deck(conn, dh, r.deck, r.deck_name, r.deck_id, r.started_ms)
    return res


def sync_accuracy(conn: sqlite3.Connection, games: Iterable) -> SyncResult:
    """Upsert games from the accuracy history (arena_stat_tracker.accuracy.collect.AccuracyGame).

    Adds the deck guesser's call, Arena's deck name and the closest meta deck. A game the
    shuffle history doesn't have yet still gets a row, with what this history knows.
    """
    from ..guesser.guess import OTHER
    have = _keys(conn)
    res = SyncResult()
    now = _now()
    with conn:
        for a in games:
            key = (a.match_id, a.game_number)
            res.new += key not in have
            res.updated += key in have
            g = a.guess or {}
            opp = g.get("answer") or ""
            if opp == OTHER:
                opp = "Off-meta deck"
            arch = (a.my_archetype or {}).get("name") or ""
            if not is_standard(a.event_id) and g.get("answer_source") != "label":
                opp = arch = ""         # the deck lists are Standard's, so any name would be wrong
            conn.execute("""
                INSERT INTO games (match_id, game_number, started_ms, event_id, ranked, opponent,
                    result, match_result, on_play, turns, deck_name, my_archetype, opp_deck,
                    opp_deck_settled, source_log, accuracy_json, updated_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(match_id, game_number) DO UPDATE SET
                    started_ms = COALESCE(started_ms, excluded.started_ms),
                    opponent = CASE WHEN opponent = '' THEN excluded.opponent ELSE opponent END,
                    turns = CASE WHEN COALESCE(turns, 0) = 0 THEN excluded.turns ELSE turns END,
                    on_play = COALESCE(on_play, excluded.on_play),
                    deck_name = CASE WHEN excluded.deck_name != '' THEN excluded.deck_name ELSE deck_name END,
                    my_archetype = excluded.my_archetype, opp_deck = excluded.opp_deck,
                    opp_deck_settled = excluded.opp_deck_settled,
                    accuracy_json = excluded.accuracy_json, updated_ms = excluded.updated_ms
            """, (a.match_id, a.game_number, a.started_ms, a.event_id, int(a.ranked), a.opponent,
                  a.result, a.match_result, None if a.on_play is None else int(a.on_play),
                  a.turns, a.my_deck_name, arch, opp, int(bool(g.get("settled"))),
                  a.source_log, json.dumps(a.to_dict()), now))
            if a.my_deck_name:
                conn.execute("""UPDATE decks SET name = ?, arena_deck_id = CASE WHEN ? != '' THEN ?
                                ELSE arena_deck_id END,
                                names_json = COALESCE(names_json, ?)
                                WHERE deck_hash = (SELECT deck_hash FROM games
                                                   WHERE match_id = ? AND game_number = ?)""",
                             (a.my_deck_name, a.my_deck_id, a.my_deck_id,
                              json.dumps(a.my_deck_cards) if a.my_deck_cards else None,
                              a.match_id, a.game_number))
    return res


def _upsert_deck(conn, dh: str, deck: list[int], name: str, arena_id: str, ms: Optional[int]) -> None:
    if not dh:
        return
    counts: dict[str, int] = {}
    for g in deck:
        counts[str(g)] = counts.get(str(g), 0) + 1
    conn.execute("""
        INSERT INTO decks (deck_hash, name, arena_deck_id, cards_json, first_ms, last_ms)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(deck_hash) DO UPDATE SET
            name = CASE WHEN excluded.name != '' THEN excluded.name ELSE name END,
            arena_deck_id = CASE WHEN excluded.arena_deck_id != '' THEN excluded.arena_deck_id
                            ELSE arena_deck_id END,
            first_ms = MIN(COALESCE(first_ms, excluded.first_ms), COALESCE(excluded.first_ms, first_ms)),
            last_ms = MAX(COALESCE(last_ms, excluded.last_ms), COALESCE(excluded.last_ms, last_ms))
    """, (dh, name, arena_id, json.dumps(counts), ms, ms))


def sync_files(conn: sqlite3.Connection, shuffle_path: Optional[str] = None,
               accuracy_path: Optional[str] = None) -> tuple[SyncResult, SyncResult]:
    """Bring the database up to date with both saved histories (missing files are skipped)."""
    from ..accuracy.collect import history_path, load_games
    from ..shuffle.collect import load_records, records_path
    sp = shuffle_path or records_path()
    ap = accuracy_path or history_path()
    s = sync_shuffle(conn, load_records(sp)) if os.path.exists(sp) else SyncResult()
    a = sync_accuracy(conn, load_games(ap)) if os.path.exists(ap) else SyncResult()
    return s, a


def count_games(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
