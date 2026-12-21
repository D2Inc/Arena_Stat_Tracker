"""Deck of the week: what Matchup Lab's Forge sims predicted vs what happened on Arena.

Sim results come from ``matchup\\results.jsonl`` (every run, merged per pair); real results
from the accuracy history (your Arena deck name + the deck guesser's call for the opponent).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Optional

from .build import OFF_META, UNCLEAR, _my_deck, _opp_deck, _pct


def _key(name: str) -> str:
    from ..matchup.grid import pair_name
    return pair_name(name)


def deck_matches(arena_name: str, deck: str) -> bool:
    """Arena names often carry a copy number: 'Mono-White Auras (5)' matches 'Mono-White Auras'."""
    return _key(deck) in _key(arena_name)


def compare(deck: str, acc_games: list, period=None, history: Optional[dict] = None) -> dict:
    if history is None:
        from ..matchup.grid import load_history
        history = load_history()
    want = _key(deck)
    sims = {opp: r for (me, opp), r in history.items() if want in me and r.games}
    real = defaultdict(lambda: [0, 0])
    for a in acc_games:
        if a.result not in ("win", "loss") or not deck_matches(_my_deck(a), deck):
            continue
        if period is not None and not period.holds(a.started_ms):
            continue
        real[_opp_deck(a)][0 if a.result == "win" else 1] += 1
    from ..matchup.grid import short_name
    table: dict[str, dict] = {}
    for opp, (w, l) in real.items():
        table[_key(opp)] = {"opp": opp, "sim": None, "sim_games": 0, "real_wins": w, "real_losses": l}
    for k, r in sims.items():
        row = table.setdefault(k, {"opp": short_name(r.opp), "sim": None, "sim_games": 0,
                                   "real_wins": 0, "real_losses": 0})
        row["sim"], row["sim_games"] = r.balanced(), len(r.games)
    rows = list(table.values())
    rows.sort(key=lambda r: (-(r["real_wins"] + r["real_losses"]), -r["sim_games"]))
    # Prediction for the decks you actually met: sim win rates weighted by how often you met each.
    num = den = 0.0
    for r in rows:
        n = r["real_wins"] + r["real_losses"]
        if n and r["sim"] is not None and r["opp"] not in (UNCLEAR, OFF_META):
            num += r["sim"] * n
            den += n
    tw = sum(r["real_wins"] for r in rows)
    tl = sum(r["real_losses"] for r in rows)
    return {"deck": deck, "rows": rows, "predicted": num / den if den else None, "predicted_games": int(den),
            "real": {"wins": tw, "losses": tl, "winrate": tw / (tw + tl) if tw + tl else None},
            "sim_opponents": len(sims)}


def render(c: dict) -> str:
    out = [f"## Sim vs real: {c['deck']}", ""]
    if not c["rows"]:
        return "\n".join(out + ["No sims or Arena games with this deck yet.", ""])
    r = c["real"]
    out.append(f"- Real record on Arena: {r['wins']}-{r['losses']} ({_pct(r['winrate'])})")
    if c["predicted"] is not None:
        out.append(f"- Matchup Lab predicted {_pct(c['predicted'])} against the decks you actually met "
                   f"({c['predicted_games']} of your games had a simmed opponent)")
    out += ["", "| Opponent deck | Sim win rate (games) | Your Arena record |", "|---|---|---|"]
    for x in c["rows"]:
        sim = f"{_pct(x['sim'])} ({x['sim_games']})" if x["sim"] is not None else "not simmed"
        n = x["real_wins"] + x["real_losses"]
        real = f"{x['real_wins']}-{x['real_losses']}" if n else "not met"
        out.append(f"| {x['opp']} | {sim} | {real} |")
    out += ["", "_Forge's AI plays both decks in the sims; treat gaps under ~10 points as noise._", ""]
    return "\n".join(out)
