"""``mtgbot-accuracy``: how often the deck guesser and the play advisor get it right.

Free: reads local files only.
It never calls Claude.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

from .. import paths
from ..cards import CardDB, find_arena_card_db
from ..guesser.guess import Guesser
from ..guesser.meta import default_meta_path, load_meta
from .collect import collect, default_logs, history_path, load_games, save_games
from .decks import decks_json, load_forge_results, render_decks
from .grade import grade_advice, grade_guesses, grade_my_decks
from .journal import accuracy_dir, journal_path, load_journal
from .report import render, summarize


def labels_path() -> str:
    return os.path.join(accuracy_dir(), "labels.json")


def load_labels() -> dict[str, str]:
    try:
        with open(labels_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="mtgbot-accuracy", description=__doc__.splitlines()[0])
    ap.add_argument("logs", nargs="*", help="Player.log files (default: archive + live logs)")
    ap.add_argument("--card-db", help="Arena's Raw_CardDatabase_*.mtga (auto-detected)")
    ap.add_argument("--meta", help="meta file for grading (default: the cached Standard meta)")
    ap.add_argument("--from-saved", action="store_true", help="skip log reading, use the saved history")
    ap.add_argument("--fresh", action="store_true", help="rebuild the history from the logs alone")
    ap.add_argument("--regrade", action="store_true", help="grade every game's deck guess again with today's meta")
    ap.add_argument("--label", nargs=2, metavar=("MATCH", "DECK"),
                    help="set the real opponent deck for a match (id or its first characters)")
    ap.add_argument("--out", help="report file (default <data dir>\\accuracy\\report.md)")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    ap.add_argument("--decks", action="store_true",
                    help="print your record per deck and per opponent deck (always saved to deck-stats.md)")
    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    err = lambda s: print("  " + s, file=sys.stderr)  # noqa: E731

    labels = load_labels()
    games = load_games() if not args.fresh else []
    if args.label:
        prefix, deck = args.label
        hits = sorted({r.match_id for r in games if r.match_id.startswith(prefix)})
        if len(hits) != 1:
            print(f"'{prefix}' matches {len(hits)} saved matches; give more of the match id.")
            return 1
        labels[hits[0]] = deck
        os.makedirs(accuracy_dir(), exist_ok=True)
        with open(labels_path(), "w", encoding="utf-8") as fh:
            json.dump(labels, fh, indent=1)
        print(f"Match {hits[0][:8]} labelled as {deck}.")
        args.from_saved = True

    logs = args.logs or default_logs()
    db = args.card_db or find_arena_card_db(paths.install_dir_from_log(logs[-1] if logs else paths.player_log()))
    cards = CardDB(db, use_scryfall=False)
    if not args.from_saved:
        if not logs:
            print("No Arena logs found. Is Detailed Logs on, and has the watcher archived any?")
            return 1
        before = len(games)
        games = collect(logs, cards, progress=err, history=games)
        err(f"lifetime history: {len(games)} games ({len(games) - before:+d})")

    meta = load_meta(args.meta or default_meta_path())
    if not meta.archetypes:
        print("No meta cached yet: run  mtgbot-deck update  first.")
        return 1
    guesser = Guesser(meta, cards)
    n = grade_guesses(games, guesser, labels, regrade=args.regrade)
    grade_my_decks(games, guesser, regrade=args.regrade)
    err(f"graded {n} game(s) against {len(meta.archetypes)} archetypes from {meta.source or 'custom lists'}")
    journal = load_journal()
    m = grade_advice(games, journal)
    err(f"advice journal: {len(journal)} suggestion(s), {m} matched to decisions ({journal_path()})")

    save_games(games)
    forge = load_forge_results()
    deck_text = render_decks(games, forge)
    deck_out = os.path.join(accuracy_dir(), "deck-stats.md")
    os.makedirs(accuracy_dir(), exist_ok=True)
    with open(deck_out, "w", encoding="utf-8") as fh:
        fh.write(deck_text)
    if args.json:
        json.dump({**summarize(games), "decks": decks_json(games, forge)}, sys.stdout, indent=1, default=str)
        print()
        return 0
    if args.decks:
        print(deck_text)
        print(f"Saved to {deck_out}")
        return 0
    text = render(games, f"{meta.source} {meta.fetched_at[:10] if meta.fetched_at else ''}".strip())
    out = args.out or os.path.join(accuracy_dir(), "report.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    print(f"Report saved to {out}\nDeck stats saved to {deck_out}\nHistory saved to {history_path()}")
    return 0


def decks_main(argv: Optional[list[str]] = None) -> int:
    """``mtgbot-decks``: your record per deck and per opponent deck (same data as mtgbot-accuracy)."""
    return main(["--decks"] + list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
