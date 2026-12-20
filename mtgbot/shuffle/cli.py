"""``mtgbot-shuffle``: test whether Arena's shuffle looks fair, from your own logs.

Free: reads local files only, never calls Claude or any web service.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

from .. import paths
from ..cards import CardDB, find_arena_card_db
from .analyze import analyze
from .collect import collect, default_logs, load_records, pack_archive, records_path, save_records
from .report import render
from .bydeck import NO_LABEL, by_deck, load_labels, render as render_by_deck, render_more
from .hands import analyze as analyze_hands, render as render_hands


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="mtgbot-shuffle", description=__doc__.splitlines()[0])
    ap.add_argument("logs", nargs="*", help="Player.log files (default: archive + live logs)")
    ap.add_argument("--card-db", help="Arena's Raw_CardDatabase_*.mtga (auto-detected)")
    ap.add_argument("--ranked", action="store_true", help="only ranked games")
    ap.add_argument("--unranked", action="store_true", help="only unranked games")
    ap.add_argument("--bo1", action="store_true", help="only best-of-one games")
    ap.add_argument("--out", help="write the report here (default <data dir>\\shuffle\\report.md)")
    ap.add_argument("--json", action="store_true", help="print the results as JSON instead")
    ap.add_argument("--games", action="store_true", help="also list every game's hands and draws")
    ap.add_argument("--from-saved", action="store_true", help="skip log reading, use the saved lifetime history")
    ap.add_argument("--fresh", action="store_true", help="rebuild the history from the logs alone")
    ap.add_argument("--hot", type=int, default=5, help="wins in a row that count as a hot streak (default 5)")
    ap.add_argument("--pack-logs", action="store_true",
                    help="after saving the history, gzip archived logs of older sessions (~10x smaller)")
    args = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    logs = args.logs or default_logs()
    db = args.card_db or find_arena_card_db(paths.install_dir_from_log(logs[-1] if logs else paths.player_log()))
    cards = CardDB(db, use_scryfall=False)

    if args.from_saved:
        recs = load_records(records_path())
    else:
        if not logs:
            print("No Arena logs found. Is Detailed Logs on, and has the watcher archived any?")
            return 1
        history = []
        if not args.fresh and os.path.exists(records_path()):
            history = load_records(records_path())
        recs = collect(logs, cards, progress=lambda s: print("  " + s, file=sys.stderr), history=history)
        save_records(recs, records_path())
        new = len(recs) - len(history)
        print(f"  lifetime history: {len(recs)} games ({new:+d}), "
              f"{os.path.getsize(records_path()) // 1024} KB at {records_path()}", file=sys.stderr)
        if args.pack_logs:
            saved = pack_archive(True, progress=lambda s: print("  " + s, file=sys.stderr))
            print(f"  packed archive logs, saved {saved // 2**20} MB", file=sys.stderr)

    only = None
    note = ""
    if args.ranked:
        only, note = (lambda r: r.ranked), ", ranked only"
    elif args.unranked:
        only, note = (lambda r: not r.ranked), ", unranked only"
    if args.bo1:
        prev = only
        only = (lambda r: r.best_of == 1 and (prev is None or prev(r)))
        note += ", best-of-one only"

    a = analyze(recs, only, hot=args.hot)
    picked = [r for r in recs if r.hands and (only is None or only(r))]
    labels = load_labels()
    card_of = cards.get if cards else (lambda g: None)
    bd = by_deck(picked, labels, card_of)
    hd = analyze_hands(picked, card_of,
                       lambda r: labels.get(r.match_id, (NO_LABEL,))[0])

    def name(grp: int) -> str:
        c = cards.get(grp) if cards else None
        return c.name if c else f"#{grp}"

    if args.json:
        json.dump({"games": a.games, "matches": a.matches,
                   "overall": [c.to_dict() for c in a.overall],
                   "by_streak": {k: [c.to_dict() for c in v] for k, v in a.by_bucket.items()},
                   "win_rates": a.win_rates, "streak_scan": a.scan,
                   "play_draw": [{k: v for k, v in r.items() if k not in ("screw", "flood", "opener")}
                                 for r in a.play_draw], "by_deck": bd, "hands": hd}, sys.stdout, indent=1, default=str)
        print()
        return 0

    text = render(a, name, note) + "\n\n" + "\n".join(render_by_deck(bd)) + "\n" + \
        "\n".join(render_more(bd["more"])) + "\n" + "\n".join(render_hands(hd))
    if args.games:
        text += "\n## Every game\n\n" + game_list(recs, name)
    out = args.out or os.path.join(paths.data_dir(), "shuffle", "report.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(text)
    print(f"\nReport saved to {out}\nGame data saved to {records_path()}")
    return 0


def game_list(recs, name) -> str:
    lines = []
    for r in recs:
        play = {True: "play", False: "draw", None: "?"}[r.on_play]
        lines.append(f"- {r.match_id[:8]} g{r.game_number} {r.event_id} on the {play}, {r.result}, "
                     f"{r.win_streak_in} wins in a row going in, deck {len(r.deck)} cards / {r.deck_lands} lands")
        for h in r.hands:
            lines.append(f"  - hand {h.mulligan + 1}: {h.lands} lands: " + " · ".join(name(c) for c in h.cards))
        if r.bottomed:
            lines.append("  - bottomed: " + " · ".join(name(c) for c in r.bottomed))
        if r.draws:
            lines.append("  - draws: " + " · ".join(
                f"T{d.turn} {name(d.grp_id)}{'' if d.fair else '*'}" for d in r.draws))
        for n in r.notes:
            lines.append(f"  - note: {n}")
    lines.append("\n`*` = drawn after the library order was changed (scry etc.), left out of the odds.")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
