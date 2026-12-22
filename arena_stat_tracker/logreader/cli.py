"""Command line: ``python -m arena_stat_tracker.logreader <command>``.

Commands
  watch     Tail the live Player.log, print the board as it changes, write a JSON snapshot.
  review    Replay a saved log and summarise every match in it.
  archive   Copy Player.log and Player-prev.log into the archive folder.
  carddb    Show which card database is in use and look up grpIds.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from typing import Optional

from .. import paths
from ..cards import CardDB, find_arena_card_db
from ..gametypes import is_standard
from .archive import archive_all, archive_log
from .parser import LogParser, iter_log_events
from .report import game_snapshot, match_review_text, tracker_snapshot
from .state import Tracker
from .tail import follow


def _cards(args) -> CardDB:
    if getattr(args, "no_cards", False):
        return CardDB(None, use_scryfall=False)
    db_path = args.card_db or find_arena_card_db(
        paths.install_dir_from_log(getattr(args, "log", None) or paths.player_log()))
    return CardDB(db_path, use_scryfall=not args.offline)


def _guesser(args, cards: CardDB, live: bool):
    """Opponent deck guesser, or None unless asked for with --guess."""
    if not getattr(args, "guess", False):
        return None
    from ..guesser.live import LiveGuesser
    return LiveGuesser(cards, meta_path=args.meta, auto_update=live and not args.offline,
                       log=lambda s: print(s, flush=True))


def _write_json(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    # Windows refuses the swap while the side panel has the file open for reading, so retry
    # briefly. If it stays locked, skip this snapshot: the next one replaces it.
    for _ in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02)


def cmd_review(args) -> int:
    cards = _cards(args)
    tracker = Tracker(cards)
    for ev in iter_log_events(args.log):
        tracker.feed(ev)
    guesser = _guesser(args, cards, live=False)
    if tracker.detailed_logs is False:
        print("Warning: this log says Detailed Logs were OFF; there is no game data in it.")
    matches = [m for m in tracker.matches if m.games]
    if args.last:
        matches = matches[-args.last:]
    if args.json:
        out = []
        for m in matches:
            out.append({
                "match_id": m.match_id, "event_id": m.event_id, "ranked": m.is_ranked,
                "opponent": m.opponent.name if m.opponent else "", "won": m.won,
                "started_ms": m.started_ms,
                "games": [game_snapshot(m, g, cards, events=10**6) for g in m.games],
                **({"opponent_guess": guesser.guess_match(m).to_dict()} if guesser else {}),
            })
        json.dump(out, sys.stdout, indent=1)
        print()
    else:
        if not matches:
            print("No games found in this log.")
        for m in matches:
            print(match_review_text(m, cards, show_events=args.events))
            if guesser:
                print("  " + guesser.guess_match(m).text(n=3).replace("\n", "\n  "))
            print()
        print(f"{len(matches)} match(es). Cards from: {cards.source}")
    cards.save_cache()
    return 0


def cmd_watch(args) -> int:
    from .dashboard import Screen, render
    screen = Screen(scroll=args.scroll, color=not args.no_color)
    notes: list[str] = []
    redraw_box = [lambda force=False: None]
    catching_up = [True]   # replaying the existing log: don't draw until we reach the live end

    def note(msg: str) -> None:
        """Status line: printed in scroll mode, kept at the bottom of the live screen otherwise."""
        notes.append(f"{time.strftime('%H:%M')} {msg}")
        del notes[:-5]
        if args.scroll or args.quiet:
            print(msg, flush=True)
        else:
            redraw_box[0](True)

    cards = _cards(args)
    note("Card names from " + ("Arena's card database" if cards.arena_db_path
                                else cards.source))
    if not args.no_archive:
        for p in archive_all(args.archive_dir):
            note(f"Archived {os.path.basename(p)}")
    # The shuffle study's tracker is the normal one plus hands and draws, for the land tally.
    from ..shuffle.collect import ShuffleTracker
    tracker = ShuffleTracker(cards)
    guesser = None
    if args.guess:
        from ..guesser.live import LiveGuesser
        guesser = LiveGuesser(cards, meta_path=args.meta, auto_update=not args.offline, log=note)
    tally_box: list[Optional[dict]] = [None]

    def update_tally() -> None:
        """Merge finished games into the lifetime history and recount flood/screw/odd."""
        if args.no_tally:
            return
        try:
            from ..shuffle.analyze import tally
            from ..shuffle.collect import (load_records, merge_records, records_from_tracker,
                                           records_path, save_records)
            path = records_path()
            hist = load_records(path) if os.path.exists(path) else []
            fresh = records_from_tracker(tracker, cards, args.log)
            recs = merge_records(hist, fresh)
            save_records(recs, path)
            tally_box[0] = tally(recs)
        except Exception as exc:       # the tally must never stop tracking
            note(f"Land tally error (tracking continues): {type(exc).__name__}: {str(exc)[:80]}")
            return
        try:
            from ..tracker import db as game_db
            conn = game_db.connect()
            try:
                keys = {(r.match_id, r.game_number) for r in fresh}
                game_db.sync_shuffle(conn, [r for r in recs if (r.match_id, r.game_number) in keys])
                from ..tracker.dashboard import dashboard_path, write_dashboard
                if os.path.exists(dashboard_path()):     # only once you've made it with arena-dashboard
                    write_dashboard(conn)
            finally:
                conn.close()
        except Exception as exc:       # the game database must never stop tracking
            note(f"Game database not updated (tracking continues): {type(exc).__name__}: {str(exc)[:80]}")
        share_games()

    def share_games() -> None:
        """Opt-in sharing for the shuffle study (off unless turned on in the tracker app)."""
        def run():
            try:
                from ..tracker import share
                n = share.share_from_history()
                if n:
                    note(f"Shared {n} game(s) with the shuffle study")
            except Exception as exc:   # sharing must never stop tracking
                note(f"Sharing failed, will retry after the next game: {type(exc).__name__}: {str(exc)[:60]}")
        threading.Thread(target=run, daemon=True).start()

    def save_previous_log() -> None:
        """Save games from Arena's previous session, in case the watcher wasn't running then."""
        if args.no_tally or os.path.abspath(args.log) != os.path.abspath(paths.player_log()):
            return
        try:
            from ..shuffle.collect import add_log_to_history, records_path
            new = add_log_to_history(paths.player_prev_log(), cards, records_path())
            if new:
                note(f"Saved {new} game(s) from the previous Arena session")
        except Exception as exc:       # saving must never stop tracking
            note(f"Previous log not saved (tracking continues): {type(exc).__name__}: {str(exc)[:80]}")

    save_previous_log()
    parser_box = [LogParser()]
    snap_path = args.snapshot or os.path.join(paths.data_dir(), "live_state.json")
    os.makedirs(os.path.dirname(snap_path), exist_ok=True)
    last_draw = [0.0]
    lock = threading.RLock()
    last_snap: list[dict] = [{}]

    def publish(snap: dict, force: bool) -> None:
        with lock:
            last_snap[0] = snap
            _write_json(snap_path, snap)
            if args.quiet or catching_up[0]:
                return
            now = time.monotonic()
            if not force and now - last_draw[0] < args.interval:
                return
            last_draw[0] = now
            screen.draw(render(snap, snap.get("opponent_guess"), notes,
                               guesser.meta_summary if guesser else "", screen.style))

    def show(force: bool = False) -> None:
        snap = tracker_snapshot(tracker, cards)
        snap["guesser_on"] = guesser is not None
        if tally_box[0] is not None:
            snap["draw_tally"] = tally_box[0]
        guess = guesser.guess_match(tracker.current_match) if guesser and snap.get("me") else None
        if guess and not is_standard(tracker.current_match.event_id or "Play"):
            guess = None            # only Standard decks can be named
        if guess:
            snap["opponent_guess"] = guess.to_dict()
        publish(snap, force)

    redraw_box[0] = show

    def listener(what: str, t: Tracker) -> None:
        if catching_up[0]:
            return
        m, g = t.current_match, t.current_game
        if what == "game_start" and m and g:
            opp = m.opponent
            note(f"Game {g.game_number} vs {opp.name if opp else '?'} [{m.event_id}]")
        elif what in ("turn", "game_over", "decision"):
            show(force=True)
        elif what == "state":
            show()
        if what == "game_over" and g:
            update_tally()
            show(force=True)
            note(f"Game {g.game_number} over: you {'won' if g.won else 'lost' if g.won is False else '?'}")
        if what == "match_over":
            update_tally()      # the match result only arrives now, after the last game_over
            if not args.no_tally:
                try:            # deck guesses, recaps, database, dashboard: in the background
                    from ..tracker.refresh import after_match
                    after_match(args.log, note)
                except Exception as exc:
                    note(f"Stats refresh not started: {type(exc).__name__}: {str(exc)[:60]}")
            if not args.no_archive:
                p = archive_log(args.log, args.archive_dir)
                if p:
                    note(f"Archived {os.path.basename(p)}")
            cards.save_cache()

    tracker.on(listener)

    def restarted() -> None:
        note("Arena restarted (new Player.log)")
        parser_box[0] = LogParser()
        tracker.reset()
        save_previous_log()
        if not args.no_archive:
            for p in archive_all(args.archive_dir):
                note(f"Archived {os.path.basename(p)}")

    # Replay what's already in the file without drawing, then go live.
    size_at_start = os.path.getsize(args.log) if os.path.exists(args.log) else 0
    read = 0
    note("Watching Player.log (Ctrl+C to stop)")
    try:
        for line in follow(args.log, from_start=True, on_restart=restarted):
            read += len(line.encode("utf-8", errors="replace"))
            for ev in parser_box[0].feed(line):
                tracker.feed(ev)
            if catching_up[0] and read >= size_at_start:
                catching_up[0] = False
                update_tally()
                if tracker.detailed_logs is False:
                    note("Detailed Logs are OFF. In Arena: Options > Account > Detailed Logs "
                         "(Plugin Support), then restart Arena.")
                show(force=True)
    except KeyboardInterrupt:
        pass
    finally:
        cards.save_cache()
        if not args.no_archive:
            archive_log(args.log, args.archive_dir)
    return 0


def cmd_archive(args) -> int:
    written = archive_all(args.archive_dir)
    for p in written:
        print(f"Archived {p}")
    if not written:
        print("Nothing new to archive.")
    print(f"Archive folder: {args.archive_dir or paths.archive_dir()}")
    return 0


def cmd_carddb(args) -> int:
    cards = _cards(args)
    print(f"Cards from: {cards.source}")
    for g in args.grp_ids:
        c = cards.get(int(g))
        print(f"{g}: {json.dumps(c.to_dict()) if c else 'not found'}")
    cards.save_cache()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="arena-log", description="Arena Player.log reader")
    ap.add_argument("--card-db", help="path to Arena's Raw_CardDatabase_*.mtga (auto-detected)")
    ap.add_argument("--offline", action="store_true", help="never call Scryfall")
    ap.add_argument("--no-cards", action="store_true", help="skip card names (show grpIds)")
    ap.add_argument("--guess", action="store_true",
                    help="turn on the opponent deck guesser (off unless asked for)")
    ap.add_argument("--no-guess", action="store_true", help=argparse.SUPPRESS)   # old flag; now the default
    ap.add_argument("--meta", help="deck guesser meta cache (default %%LOCALAPPDATA%%\\ArenaStatTracker\\meta\\standard.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("watch", help="follow the live log")
    w.add_argument("--log", default=paths.player_log())
    w.add_argument("--snapshot", help="where to write live JSON state")
    w.add_argument("--interval", type=float, default=1.0, help="min seconds between screen updates")
    w.add_argument("--quiet", action="store_true", help="only write the JSON snapshot")
    w.add_argument("--scroll", action="store_true", help="print each update below the last instead of redrawing")
    w.add_argument("--no-color", action="store_true", help="plain text, no colours")
    w.add_argument("--no-archive", action="store_true")
    w.add_argument("--archive-dir")
    w.add_argument("--no-tally", action="store_true",
                   help="don't keep the flood / screw / odd-draw tally (shuffle/games.json)")
    w.set_defaults(fn=cmd_watch)

    r = sub.add_parser("review", help="summarise a saved log")
    r.add_argument("log", nargs="?", default=paths.player_log())
    r.add_argument("--last", type=int, help="only the last N matches")
    r.add_argument("--events", action="store_true", help="include the play-by-play")
    r.add_argument("--json", action="store_true", help="machine-readable output")
    r.set_defaults(fn=cmd_review)

    a = sub.add_parser("archive", help="copy Arena logs into the archive")
    a.add_argument("--archive-dir")
    a.set_defaults(fn=cmd_archive)

    c = sub.add_parser("carddb", help="look up cards by grpId")
    c.add_argument("grp_ids", nargs="*")
    c.set_defaults(fn=cmd_carddb)

    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # card names with accents
        except (AttributeError, ValueError):
            pass
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
