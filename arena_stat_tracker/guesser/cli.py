"""Command line: ``arena-deck <command>`` (or ``python -m arena_stat_tracker.guesser``).

Commands
  update   Download the current Standard meta from MTGGoldfish into the local cache.
  list     Show the cached archetypes.
  guess    Guess the opponent's deck from the live game (or cards you type in).
  review   Guess the opponent's deck for each match in a saved log.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Optional

from .. import paths
from .goldfish import FetchError, Http, fetch_meta
from .guess import Guesser, match_seen
from .meta import custom_dir, default_meta_path, load_meta


def _cards(args):
    if args.no_cards:
        return None
    from ..cards import CardDB, find_arena_card_db
    db = args.card_db or find_arena_card_db(paths.install_dir_from_log(paths.player_log()))
    return CardDB(db, use_scryfall=False) if db else None


def cmd_update(args) -> int:
    try:
        meta = fetch_meta(max_archetypes=args.max_archetypes, min_share=args.min_share,
                          decks_per_archetype=args.decks, http=Http(delay=args.delay), log=print)
    except FetchError as exc:
        print(f"Update failed: {exc}")
        print("You can still add decks by hand: save Arena exports as .txt files in " + custom_dir())
        return 1
    path = meta.save(args.meta)
    print(f"Saved {len(meta.archetypes)} archetypes to {path}")
    return 0


def cmd_list(args) -> int:
    meta = load_meta(args.meta)
    if not meta.archetypes:
        print(f"No meta cached at {args.meta or default_meta_path()}. Run: arena-deck update")
        return 1
    age = meta.age_days
    print(f"{meta.source or 'custom'} meta, fetched {meta.fetched_at or '?'}"
          + (f" ({age:.1f} days ago)" if age is not None else ""))
    for a in sorted(meta.archetypes, key=lambda a: -a.meta_share):
        tag = " [custom]" if a.custom else ""
        print(f"  {a.meta_share:6.1%}  {a.name} ({a.colors or '?'}){tag}  {len(a.decks)} list(s)"
              + (f"  key: {', '.join(a.key_cards)}" if a.key_cards else ""))
    return 0


def _parse_typed_cards(text: str) -> list[dict]:
    out = []
    # Semicolons or new lines separate cards; commas belong to names ("Momo, Friendly Flier").
    for part in re.split(r"[;\n|]", text):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(?:(\d+)\s*x?\s+)?(.+?)(?:\s+x(\d+))?$", part)
        copies = int(m.group(1) or m.group(3) or 1)
        out.append({"name": m.group(2).strip(), "copies": copies})
    return out


def cmd_guess(args) -> int:
    meta = load_meta(args.meta)
    guesser = Guesser(meta, _cards(args))
    game_number = args.game or 1
    if args.cards:
        seen = _parse_typed_cards(args.cards)
    else:
        path = args.state or os.path.join(paths.data_dir(), "live_state.json")
        try:
            with open(path, encoding="utf-8") as fh:
                snap = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"Can't read {path}: {exc}. Is `arena-log watch` running?")
            return 1
        seen = snap.get("opponent_cards_seen", [])
        game_number = args.game or snap.get("game_number") or 1
    g = guesser.guess(seen, game_number=game_number)
    if args.json:
        json.dump(g.to_dict(), sys.stdout, indent=1)
        print()
    else:
        print(g.text(n=args.top))
    return 0


def cmd_review(args) -> int:
    from ..cards import CardDB, find_arena_card_db
    from ..logreader import replay
    db = args.card_db or find_arena_card_db(paths.install_dir_from_log(args.log))
    cards = CardDB(db, use_scryfall=False) if db and not args.no_cards else None
    guesser = Guesser(load_meta(args.meta), cards)
    tracker = replay(args.log, cards)
    matches = [m for m in tracker.matches if m.games]
    if args.last:
        matches = matches[-args.last:]
    for m in matches:
        opp = m.opponent
        print(f"=== vs {opp.name if opp else '?'} [{m.event_id}] {m.outcome}  ({m.match_id})")
        seen = match_seen(m, cards)
        g = guesser.guess(seen, game_number=m.games[-1].game_number)
        print("  Opponent showed: " + (", ".join(
            f"{s['name']}{' x' + str(s['copies']) if s['copies'] > 1 else ''}" for s in seen) or "-"))
        print("  " + g.text(n=args.top).replace("\n", "\n  "))
        print()
    print(f"{len(matches)} match(es).")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="arena-deck", description="Guess the opponent's Standard deck")
    ap.add_argument("--meta", help="meta cache file (default %%LOCALAPPDATA%%\\ArenaStatTracker\\meta\\standard.json)")
    ap.add_argument("--card-db", help="Arena's Raw_CardDatabase_*.mtga (auto-detected)")
    ap.add_argument("--no-cards", action="store_true", help="don't use Arena's card database")
    sub = ap.add_subparsers(dest="cmd", required=True)

    u = sub.add_parser("update", help="download the current meta from MTGGoldfish")
    u.add_argument("--max-archetypes", type=int, default=40)
    u.add_argument("--min-share", type=float, default=0.003, help="skip archetypes below this share (0.003 = 0.3%%)")
    u.add_argument("--decks", type=int, default=2, help="recent decks to fetch per archetype, on top of its main list")
    u.add_argument("--delay", type=float, default=1.0, help="seconds between requests")
    u.set_defaults(fn=cmd_update)

    lst = sub.add_parser("list", help="show cached archetypes")
    lst.set_defaults(fn=cmd_list)

    g = sub.add_parser("guess", help="guess from the live game or typed cards")
    g.add_argument("--state", help="live_state.json to read (default: the one `arena-log watch` writes)")
    g.add_argument("--cards", help='cards seen, e.g. "Momo, Friendly Flier; 2 Sage of the Skies"')
    g.add_argument("--game", type=int, help="game number in the match (2+ counts sideboards)")
    g.add_argument("--top", type=int, default=5)
    g.add_argument("--json", action="store_true")
    g.set_defaults(fn=cmd_guess)

    r = sub.add_parser("review", help="guess each opponent's deck in a saved log")
    r.add_argument("log", nargs="?", default=paths.player_log())
    r.add_argument("--last", type=int)
    r.add_argument("--top", type=int, default=3)
    r.set_defaults(fn=cmd_review)

    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
