"""Markdown for a recap: headlines first (read them out), then the full tables."""

from __future__ import annotations

import datetime as dt

from .build import _pct


def _wl(r: dict) -> str:
    if not r or not r.get("games"):
        return "-"
    return f"{r['wins']}-{r['losses']} ({_pct(r['winrate'])})"


def _hm(ms) -> str:
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%I:%M %p").lstrip("0") if ms else "?"


def render(s: dict) -> str:
    p = s["period"]
    out = [f"# My MTG Arena recap: {p['label']}", ""]
    rec = s["record"]
    if not rec["games"]:
        out.append("No finished games in this period.")
        return "\n".join(out) + "\n"
    out += ["## Headlines", ""] + [f"- {h}" for h in s.get("headlines", [])] + [""]

    out += ["## The numbers", "", "| Stat | Value |", "|---|---|",
            f"| Record | {_wl(rec)} |",
            f"| Ranked games | {s['ranked_games']} of {rec['games']} |"]
    if s.get("lifetime"):
        out.append(f"| Lifetime record (for comparison) | {_wl(s['lifetime'])} |")
    out += [f"| On the play | {_wl(s['on_play'])} |", f"| On the draw | {_wl(s['on_draw'])} |"]
    m = s["mulligans"]
    out += [f"| Games with a mulligan | {m['games']} (record {_wl(m['record'])}) |",
            f"| Kept 7 | {_wl(m['kept_seven'])} |"]
    oh = s["opening_hands"]
    if oh["hands"]:
        out.append(f"| Lands in first 7 cards dealt | {oh['avg_lands']:.2f} avg (fair shuffle {oh['fair_avg']:.2f}) |")
    dr = s["draws"]
    if dr["draws"]:
        out.append(f"| Lands drawn after the keep | {dr['lands']:.0f} of {dr['draws']} draws (fair {dr['fair_lands']:.1f} +/- {dr['sd']:.1f}) |")
    for key, name in (("flood", "Flooded games"), ("screw", "Mana-screwed games"), ("odd", "Unusual-draw games")):
        f = s[key]
        if f["judged"]:
            out.append(f"| {name} | {f['count']} of {f['judged']} (fair avg {f['fair']:.1f}; record {_wl(f['record'])}) |")
    st = s["streaks"]
    out += [f"| Best win streak | {st['best_win']} |", f"| Worst losing streak | {st['worst_loss']} |"]
    if s.get("rank"):
        rk = s["rank"]
        out.append(f"| Rank | {rk['start']} -> {rk['end']} (peak {rk['peak']}) |")
    t = s["time"]
    out.append(f"| First / last game | {_hm(t['first'])} / {_hm(t['last'])}"
               + (f" ({t['active_days']} day{'s' if t['active_days'] != 1 else ''} played)" if p["days"] > 1 else "") + " |")
    if s.get("avg_turns"):
        out.append(f"| Average game length | {s['avg_turns']:.1f} turns (Arena counts both players' turns) |")
    if s.get("fastest_win"):
        out.append(f"| Fastest win | {s['fastest_win']['turns']} turns vs {s['fastest_win']['vs']} |")
    if s.get("longest_game"):
        lg = s["longest_game"]
        out.append(f"| Longest game | {lg['turns']} turns vs {lg['vs']} ({lg['result']}) |")
    out.append("")

    if s.get("by_day"):
        out += ["## By day", "", "| Day | Record |", "|---|---|"]
        for d, r in s["by_day"].items():
            out.append(f"| {dt.date.fromisoformat(d).strftime('%a %b %d')} | {_wl(r)} |")
        out.append("")
    if s.get("kept_lands"):
        out += ["## Record by lands kept in the opening hand", "", "| Lands kept | Record |", "|---|---|"]
        out += [f"| {k} | {_wl(r)} |" for k, r in s["kept_lands"].items()] + [""]
    if s.get("by_hour"):
        out += ["## Record by hour started", "", "| Hour | Record |", "|---|---|"]
        out += [f"| {dt.time(int(h)).strftime('%I %p').lstrip('0')} | {_wl(r)} |" for h, r in s["by_hour"].items()] + [""]
    if s.get("my_decks"):
        out += ["## Decks I played", "", "| Deck | Record |", "|---|---|"]
        out += [f"| {k} | {_wl(r)} |" for k, r in s["my_decks"].items()] + [""]
    if s.get("opp_decks"):
        out += ["## Opponent decks (deck guesser's call)", "", "| Deck | Games | My record |", "|---|---|---|"]
        out += [f"| {k} | {r['games']} | {_wl(r)} |" for k, r in s["opp_decks"].items()] + [""]
    if s.get("opp_cards"):
        out += ["## Cards opponents showed most (games seen in)", ""]
        out += [f"- {c}: {k}" for c, k in s["opp_cards"]] + [""]
    miss = rec["games"] - s.get("matched_to_deck_data", 0)
    if miss:
        out += [f"_{miss} game(s) have no deck data yet: run `mtgbot-recap --update` (or `mtgbot-accuracy`) to add it._", ""]
    out.append("_Your own games only. Built from your Arena logs by mtgbot-recap._")
    return "\n".join(out) + "\n"
