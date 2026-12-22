"""``arena-history``: your match history from the game database.

Free and local: reads the saved game histories (and, with --update, your Arena logs). No
Claude, no web.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from typing import Optional

from . import db
from .history import match_rows, render_table, summary


def _card_names():
    """Card names from Arena's card database, when it can be found (for deck-version changes)."""
    try:
        from ..cards import CardDB
        db_ = CardDB.auto(use_scryfall=False)
        return lambda g: db_.name(g) if db_.arena_db_path else ""
    except Exception:
        return None


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="arena-history", description=__doc__.splitlines()[0])
    ap.add_argument("view", nargs="?", default="matches", choices=["matches", "decks", "rank", "matchups", "repeats", "types"],
                    help="matches (default): match list; decks: record per deck and deck version; "
                         "rank: rank by day; matchups: your decks against each opponent deck; "
                         "repeats: the same opponent deck in back-to-back matches; "
                         "types: record per game type (Standard Bo1, Standard Bo3, Historic Bo1...)")
    ap.add_argument("--update", action="store_true",
                    help="read new games from your Arena logs (and archived logs) first")
    ap.add_argument("--last", type=int, default=25, help="how many matches to show (default 25)")
    ap.add_argument("--all", action="store_true", help="show every match")
    ap.add_argument("--deck", help="only matches with this deck (Arena name, loosely)")
    ap.add_argument("--since", help="only matches on or after this date (YYYY-MM-DD)")
    ap.add_argument("--ranked", action="store_true", help="only ranked matches")
    ap.add_argument("--type", metavar="TYPE", help='only one game type, e.g. "standard bo3", bo1, historic, "quick draft"')
    ap.add_argument("--json", action="store_true", help="print the matches as JSON")
    ap.add_argument("--db", help=f"database file (default {db.db_path()})")
    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    if args.update:
        from ..recap.cli import _update
        _update()
    conn = db.connect(args.db)
    s, a = db.sync_files(conn)
    print(f"Game database: {db.count_games(conn)} game(s) "
          f"({s.new + a.new} new) in {args.db or db.db_path()}", file=sys.stderr)
    if args.view != "matches":
        from . import stats
        if args.view == "decks":
            res = stats.deck_stats(conn, ranked_only=args.ranked, name_of=_card_names(), game_type=args.type)
            text = stats.render_decks([d for d in res if not args.deck or args.deck.lower() in d["deck"].lower()])
        elif args.view == "rank":
            res = stats.rank_history(conn, game_type=args.type)
            text = stats.render_rank(res)
        elif args.view == "repeats":
            # Only a game type can be picked (each has its own matchmaking); leaving out anything
            # else would put matches next to each other that weren't.
            res = stats.opponent_repeats(match_rows(conn, game_type=args.type))
            text = stats.render_repeats(res)
        elif args.view == "types":
            res = stats.type_stats(match_rows(conn, deck=args.deck, ranked_only=args.ranked, game_type=args.type))
            text = stats.render_types(res)
        else:
            res = stats.matchup_stats(conn, deck=args.deck, ranked_only=args.ranked, game_type=args.type)
            text = stats.render_matchups(res)
        if args.json:
            json.dump(res, sys.stdout, indent=1, default=str)
            print()
        else:
            print(text if res else "No matches yet. Run with --update to read your Arena logs.")
        return 0
    since = dt.date.fromisoformat(args.since) if args.since else None
    rows = match_rows(conn, deck=args.deck, since=since, ranked_only=args.ranked,
                      limit=None if args.all else args.last, game_type=args.type)
    if args.json:
        json.dump(rows, sys.stdout, indent=1, default=str)
        print()
        return 0
    if not rows:
        print("No matches yet. Run with --update to read your Arena logs.")
        return 0
    print(render_table(rows))
    print()
    print(summary(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
