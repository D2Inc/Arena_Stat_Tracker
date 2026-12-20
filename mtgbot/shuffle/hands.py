"""Which opening hands win: kept hands of games I won vs games I lost.

For every finished game: the hand I kept (after London-mulligan bottoming), its land count,
its cheap spells (mana value 2 or less, X counted as 0), its size, and whether I was on the
play. Win rate is then grouped by each of those, overall and per deck.

This is about play, not the shuffler: a good hand is what I keep, and keeping is my choice.
Small groups swing a lot, so a "best hand" needs about 10+ games behind it before it means much.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Callable, Optional

from .collect import GameRecord

MIN_GAMES = 5


def mana_value(cost: str) -> int:
    mv = 0
    for sym in re.findall(r"\{([^}]*)\}", cost or ""):
        if sym.isdigit():
            mv += int(sym)
        elif sym.upper() not in ("X", "Y", "Z"):
            mv += 1
    return mv


def kept_hand(r: GameRecord) -> Optional[list[int]]:
    if not r.hands:
        return None
    cards = list(r.hands[-1].cards)
    for g in r.bottomed:
        if g in cards:
            cards.remove(g)
    return cards


def hand_row(r: GameRecord, card_of: Callable[[int], object]) -> Optional[dict]:
    if r.result not in ("win", "loss"):
        return None
    cards = kept_hand(r)
    if cards is None:
        return None
    lands = cheap = known = 0
    for g in cards:
        c = card_of(g)
        if c is None:
            continue
        known += 1
        if "Land" in (c.types or []):
            lands += 1
        elif mana_value(c.mana_cost) <= 2:
            cheap += 1
    if known < len(cards):
        return None
    return {"match_id": r.match_id, "game": r.game_number, "won": r.result == "win", "size": len(cards),
            "lands": lands, "spells": len(cards) - lands, "cheap": cheap, "on_play": r.on_play}


def _group(rows: list[dict], key: Callable[[dict], str]) -> list[dict]:
    g: dict[str, list[bool]] = defaultdict(list)
    for x in rows:
        g[key(x)].append(x["won"])
    out = [{"hand": k, "games": len(v), "wins": sum(v), "winrate": sum(v) / len(v)} for k, v in g.items()]
    return sorted(out, key=lambda x: x["hand"])


def _lands_label(x: dict) -> str:
    return f"{x['lands']} land{'s' if x['lands'] != 1 else ''}" if x["lands"] < 5 else "5+ lands"


def analyze(recs: list[GameRecord], card_of, deck_of: Optional[Callable[[GameRecord], str]] = None) -> dict:
    rows, deck_rows = [], defaultdict(list)
    for r in recs:
        x = hand_row(r, card_of)
        if x is None:
            continue
        rows.append(x)
        if deck_of:
            deck_rows[deck_of(r)].append(x)
    wins = [x for x in rows if x["won"]]
    losses = [x for x in rows if not x["won"]]

    def avg(xs, k):
        return sum(x[k] for x in xs) / len(xs) if xs else None

    by_shape = _group(rows, lambda x: f"{x['size']} cards: {_lands_label(x)}, {min(x['cheap'], 3)}"
                      f"{'+' if x['cheap'] >= 3 else ''} cheap spell{'s' if x['cheap'] != 1 else ''}")
    best = max((s for s in by_shape if s["games"] >= MIN_GAMES), key=lambda s: (s["winrate"], s["games"]),
               default=None)
    per_deck = {}
    for d, xs in deck_rows.items():
        if len(xs) < MIN_GAMES:
            continue
        gl = _group(xs, _lands_label)
        b = max((s for s in gl if s["games"] >= 3), key=lambda s: (s["winrate"], s["games"]), default=None)
        per_deck[d] = {"games": len(xs), "by_lands": gl, "best": b}
    return {
        "games": len(rows),
        "wins_vs_losses": {k: {"wins": avg(wins, k), "losses": avg(losses, k)}
                           for k in ("lands", "cheap", "size")},
        "by_lands": _group(rows, _lands_label),
        "by_size": _group(rows, lambda x: f"{x['size']} cards" + (" (no mulligan)" if x["size"] == 7 else "")),
        "by_lands_side": _group([x for x in rows if x["on_play"] is not None],
                                lambda x: f"{_lands_label(x)}, on the {'play' if x['on_play'] else 'draw'}"),
        "by_shape": by_shape, "best": best, "per_deck": per_deck,
    }


def _t(rows: list[dict], head: str) -> list[str]:
    L = [f"| {head} | Games | Won | Win rate |", "|---|---|---|---|"]
    for s in rows:
        L.append(f"| {s['hand']} | {s['games']} | {s['wins']} | {s['winrate']:.0%} |")
    return L


def render(res: dict) -> list[str]:
    L = ["## Opening hands: wins vs losses", ""]
    if not res["games"]:
        return L + ["No finished games with a known kept hand yet.", ""]
    wl = res["wins_vs_losses"]
    L += [f"From {res['games']} finished games, the hand I kept after any mulligan. This is about my "
          "keeps and my decks, not the shuffler. Groups under 10 games swing a lot.", "",
          "| Kept hand, on average | Games I won | Games I lost |", "|---|---|---|"]
    for k, label in (("lands", "Lands"), ("cheap", "Cheap spells (mana value 2 or less)"), ("size", "Cards")):
        w, l = wl[k]["wins"], wl[k]["losses"]
        L.append(f"| {label} | {w:.2f} | {l:.2f} |" if w is not None and l is not None else f"| {label} | - | - |")
    L += [""] + _t(res["by_lands"], "Lands kept") + [""] + _t(res["by_size"], "Hand size") + [""]
    L += _t(res["by_lands_side"], "Lands kept, play or draw") + [""]
    L += _t([s for s in res["by_shape"] if s["games"] >= 3], "Hand shape (3+ games)") + [""]
    b = res["best"]
    if b:
        L += [f"**Best hand so far:** {b['hand']}, won {b['wins']} of {b['games']} ({b['winrate']:.0%}). "
              f"Among hand shapes with {MIN_GAMES}+ games.", ""]
    if res["per_deck"]:
        L += ["### Best land count by deck", "", "| Deck | Games | Best kept lands (3+ games) | Won |",
              "|---|---|---|---|"]
        for d, x in sorted(res["per_deck"].items(), key=lambda kv: -kv[1]["games"]):
            b = x["best"]
            won = "{} of {} ({:.0%})".format(b["wins"], b["games"], b["winrate"]) if b else "-"
            L.append(f"| {d} | {x['games']} | {b['hand'] if b else '-'} | {won} |")
        L.append("")
    return L
