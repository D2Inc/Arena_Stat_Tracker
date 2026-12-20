"""``mtgbot-recap``: a daily or weekly recap of your own games, for videos and posts.

Free: reads your saved game histories (and, with --update, your Arena logs). No Claude, no web.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import os
import sys
from typing import Optional

from .. import paths
from ..shuffle.collect import load_records, records_path
from .build import Period, day_period, recap, week_period
from .render import render


def recap_dir() -> str:
    return os.path.join(paths.data_dir(), "recap")


def _update() -> None:
    """Read new games from the logs into both histories (same as running the two tools)."""
    from ..accuracy.cli import main as accuracy_main
    from ..shuffle.cli import main as shuffle_main
    for name, fn, args in (("shuffle history", shuffle_main, []), ("deck history", accuracy_main, ["--json"])):
        print(f"  updating {name} ...", file=sys.stderr)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                fn(args)
        except SystemExit:
            pass
        except Exception as exc:  # keep going: the recap still works from what's saved
            print(f"  {name} update failed: {exc}", file=sys.stderr)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="mtgbot-recap", description=__doc__.splitlines()[0])
    ap.add_argument("when", nargs="?", default="today",
                    help="today (default), yesterday, week, lastweek, or a date YYYY-MM-DD")
    ap.add_argument("--week", action="store_true", help="the Monday-Sunday week holding that date")
    ap.add_argument("--from", dest="start", help="custom range start YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="custom range end YYYY-MM-DD (default today)")
    ap.add_argument("--update", action="store_true", help="read new games from your Arena logs first")
    ap.add_argument("--deck", help="only games with this deck (Arena name, loosely), plus Matchup Lab sims vs real")
    ap.add_argument("--json", action="store_true", help="print the numbers as JSON")
    ap.add_argument("--out", help="write the recap here (default <data dir>\\recap\\<period>.md)")
    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    today = dt.date.today()
    w = args.when.lower()
    if args.start:
        s = dt.date.fromisoformat(args.start)
        e = dt.date.fromisoformat(args.end) if args.end else today
        period, slug = Period(s, e, f"{s:%b %d} - {e:%b %d, %Y}"), f"{s}_to_{e}"
    else:
        week = args.week or w in ("week", "lastweek")
        day = {"today": today, "week": today, "yesterday": today - dt.timedelta(days=1),
               "lastweek": today - dt.timedelta(days=7)}.get(w)
        if day is None:
            try:
                day = dt.date.fromisoformat(args.when)
            except ValueError:
                ap.error(f"don't know the period '{args.when}'")
        period = week_period(day) if week else day_period(day)
        slug = f"week-{period.start}" if week else f"{day}"

    if args.update:
        _update()
    games = load_records(records_path()) if os.path.exists(records_path()) else []
    try:
        from ..accuracy.collect import load_games
        acc = load_games()
    except Exception:
        acc = []
    comp = None
    if args.deck:
        from .simvsreal import compare, deck_matches, render as render_comp
        from .build import _my_deck
        keep = {(a.match_id, a.game_number) for a in acc if deck_matches(_my_deck(a), args.deck)}
        mine = [r for r in games if (r.match_id, r.game_number) in keep]
        res = recap(mine, period, acc, lifetime=mine)
        res["period"]["label"] += f" - {args.deck}"
        comp = compare(args.deck, acc, period)
        res["sim_vs_real"] = comp
        slug += "-" + "".join(ch if ch.isalnum() else "-" for ch in args.deck.lower()).strip("-")
    else:
        res = recap(games, period, acc, lifetime=games)
    if args.json:
        json.dump(res, sys.stdout, indent=1, default=str)
        print()
        return 0
    text = render(res)
    if comp is not None:
        text += "\n" + render_comp(comp)
    out = args.out or os.path.join(recap_dir(), slug + ".md")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    print(f"Saved to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
