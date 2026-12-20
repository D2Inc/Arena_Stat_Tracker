"""Your record with each deck you play, split by the opponent deck it faced.

Real Arena games come from the lifetime history (``games.json``): your deck is the one Arena
says you picked for the event (its name in your collection), the opponent's deck is the deck
guesser's final call for the match. Simulated games from ``mtgbot-matchup`` (Forge AI) are
kept in their own file and shown in their own section, never mixed into the real numbers.
"""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from ..guesser.guess import OTHER
from .collect import AccuracyGame

UNCLEAR = "Unclear (too few cards seen)"
OFF_META = "Off-meta deck"


def opponent_deck(r: AccuracyGame) -> str:
    g = r.guess or {}
    if not g.get("answer") or not g.get("settled"):
        return UNCLEAR
    return OFF_META if g["answer"] == OTHER else g["answer"]


def my_deck(r: AccuracyGame) -> str:
    if r.my_deck_name:
        return r.my_deck_name
    arch = (r.my_archetype or {}).get("name")
    if arch and arch != OTHER:
        return f"Unnamed {arch}"
    return "Unnamed deck"


@dataclass
class Record:
    wins: int = 0
    losses: int = 0
    play: list = field(default_factory=lambda: [0, 0])
    draw: list = field(default_factory=lambda: [0, 0])
    ranked: int = 0
    first_ms: Optional[int] = None
    last_ms: Optional[int] = None

    def add(self, r: AccuracyGame) -> None:
        won = r.result == "win"
        if won:
            self.wins += 1
        else:
            self.losses += 1
        if r.on_play is True:
            self.play[0 if won else 1] += 1
        elif r.on_play is False:
            self.draw[0 if won else 1] += 1
        self.ranked += int(r.ranked)
        if r.started_ms:
            self.first_ms = min(self.first_ms or r.started_ms, r.started_ms)
            self.last_ms = max(self.last_ms or 0, r.started_ms)

    @property
    def games(self) -> int:
        return self.wins + self.losses

    @property
    def winrate(self) -> Optional[float]:
        return self.wins / self.games if self.games else None

    def to_dict(self) -> dict:
        return {"games": self.games, "wins": self.wins, "losses": self.losses, "winrate": self.winrate,
                "on_play": self.play, "on_draw": self.draw, "ranked_games": self.ranked}


def _wl(x: list) -> str:
    w, l = x
    return f"{w}-{l} ({w / (w + l):.0%})" if w + l else "-"


def _rate(rec: Record) -> str:
    return f"{rec.wins}-{rec.losses} ({rec.winrate:.0%})" if rec.games else "-"


def summarize_decks(games: list[AccuracyGame]) -> dict:
    """{"decks": {my deck: {"record", "archetype", "vs": {opp: Record}}}, "vs": {opp: Record}}."""
    decks: dict[str, dict] = {}
    vs_all: dict[str, Record] = defaultdict(Record)
    for r in games:
        if r.result not in ("win", "loss"):
            continue
        name = my_deck(r)
        d = decks.setdefault(name, {"record": Record(), "vs": defaultdict(Record), "archetype": "",
                                    "matches": {}})
        d["record"].add(r)
        opp = opponent_deck(r)
        d["vs"][opp].add(r)
        vs_all[opp].add(r)
        arch = (r.my_archetype or {}).get("name")
        if arch:
            d["archetype"] = "off-meta" if arch == OTHER else arch
        d["matches"][r.match_id] = r.match_result if r.match_result in ("win", "loss") else r.result
    return {"decks": decks, "vs": dict(vs_all)}


def load_forge_results(path: Optional[str] = None) -> list[dict]:
    """Rows saved by ``mtgbot-matchup`` (one JSON object per line)."""
    if path is None:
        try:
            from ..matchup.sim import history_path
            path = history_path()
        except Exception:
            return []
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def _forge_table(rows: list[dict]) -> list[str]:
    agg: dict[tuple, dict] = {}
    for x in rows:
        k = (x.get("me", "?"), x.get("opp", "?"))
        a = agg.setdefault(k, {"w": 0, "l": 0, "play": [0, 0], "draw": [0, 0], "runs": 0, "last": ""})
        a["w"] += int(x.get("wins") or 0)
        a["l"] += int(x.get("losses") or 0)
        for side in ("play", "draw"):
            v = x.get(side) or [0, 0]
            a[side][0] += int(v[0])
            a[side][1] += int(v[1])
        a["runs"] += 1
        a["last"] = max(a["last"], x.get("started", "") or "")
    L = ["| Your deck | Opponent deck | Games | Win (50/50 play/draw) | On play | On draw | Last run |",
         "|---|---|---|---|---|---|---|"]
    for (me, opp), a in sorted(agg.items()):
        p, d = a["play"], a["draw"]
        pr = p[0] / sum(p) if sum(p) else None
        dr = d[0] / sum(d) if sum(d) else None
        bal = (pr + dr) / 2 if pr is not None and dr is not None else (
            a["w"] / (a["w"] + a["l"]) if a["w"] + a["l"] else None)
        L.append(f"| {me} | {opp} | {a['w'] + a['l']} | {f'{bal:.0%}' if bal is not None else '-'} | "
                 f"{_wl(p)} | {_wl(d)} | {a['last'][:10]} |")
    return L


def render_decks(games: list[AccuracyGame], forge: Optional[list[dict]] = None) -> str:
    s = summarize_decks(games)
    L = ["# Your decks and matchups\n",
         f"From {sum(d['record'].games for d in s['decks'].values())} finished Arena games. "
         f"Made {time.strftime('%Y-%m-%d %H:%M')}.\n",
         "Your deck is the one you picked in Arena (its name in your collection). The opponent's deck "
         "is the deck guesser's final call from every card they showed; games where it stayed unsure "
         "are grouped as unclear. Small samples swing a lot: treat anything under ~20 games as a hint.\n"]
    L.append("## Your decks\n")
    L.append("| Deck | Closest meta deck | Games | Record | On play | On draw | Matches | Last played |")
    L.append("|---|---|---|---|---|---|---|---|")
    order = sorted(s["decks"].items(), key=lambda kv: -kv[1]["record"].games)
    for name, d in order:
        rec = d["record"]
        mw = sum(1 for v in d["matches"].values() if v == "win")
        ml = sum(1 for v in d["matches"].values() if v == "loss")
        last = time.strftime("%Y-%m-%d", time.localtime(rec.last_ms / 1000)) if rec.last_ms else "?"
        L.append(f"| {name} | {d['archetype'] or '?'} | {rec.games} | {_rate(rec)} | {_wl(rec.play)} | "
                 f"{_wl(rec.draw)} | {mw}-{ml} | {last} |")
    L.append("")
    for name, d in order:
        L.append(f"### {name}\n")
        L.append("| Against | Games | Record | On play | On draw |")
        L.append("|---|---|---|---|---|")
        for opp, rec in sorted(d["vs"].items(), key=lambda kv: (-kv[1].games, kv[0])):
            L.append(f"| {opp} | {rec.games} | {_rate(rec)} | {_wl(rec.play)} | {_wl(rec.draw)} |")
        L.append("")
    L.append("## All your decks against each opponent deck\n")
    L.append("| Opponent deck | Games | Your record | On play | On draw |")
    L.append("|---|---|---|---|---|")
    for opp, rec in sorted(s["vs"].items(), key=lambda kv: (-kv[1].games, kv[0])):
        L.append(f"| {opp} | {rec.games} | {_rate(rec)} | {_wl(rec.play)} | {_wl(rec.draw)} |")
    L.append("")
    L.append("## Simulated matchups (Forge AI, from mtgbot-matchup)\n")
    if forge:
        L.append("Kept separate from your real games: these are the Forge AI playing both decks.\n")
        L += _forge_table(forge)
    else:
        L.append("No simulations saved yet. Runs of `mtgbot-matchup` show up here.")
    return "\n".join(L) + "\n"


def decks_json(games: list[AccuracyGame], forge: Optional[list[dict]] = None) -> dict:
    s = summarize_decks(games)
    return {"decks": {k: {"archetype": d["archetype"], **d["record"].to_dict(),
                          "vs": {o: r.to_dict() for o, r in d["vs"].items()}}
                      for k, d in s["decks"].items()},
            "vs": {o: r.to_dict() for o, r in s["vs"].items()},
            "forge_runs": len(forge or [])}
