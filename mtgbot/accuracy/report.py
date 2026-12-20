"""Turn the graded history into numbers and a Markdown report."""

from __future__ import annotations

import statistics
import time
from collections import Counter, defaultdict
from typing import Optional

from ..guesser.guess import OTHER
from .collect import AccuracyGame
from .grade import CHECK_TURNS, MIN_CARDS, SETTLED_P, advice_correct


def _pct(a: int, b: int) -> str:
    return f"{a / b:.0%} ({a}/{b})" if b else "n/a"


def summarize(games: list[AccuracyGame]) -> dict:
    graded = [r for r in games if r.guess and r.result != "unfinished"]
    clear = [r for r in graded if r.guess.get("settled")]
    known = [r for r in clear if r.guess["answer"] != OTHER]
    off = [r for r in clear if r.guess["answer"] == OTHER]

    def right_at(rows: list[AccuracyGame], field: str = "right_at") -> dict:
        out = {}
        for t in CHECK_TURNS:
            vals = [r.guess.get(field, {}).get(str(t)) for r in rows]
            vals = [v for v in vals if v is not None]
            out[t] = (sum(vals), len(vals))
        return out

    locked = [r.guess["locked_turn"] for r in known if r.guess.get("locked_turn")]
    by_arch: dict[str, list[AccuracyGame]] = defaultdict(list)
    for r in known:
        by_arch[r.guess["answer"]].append(r)

    # ----- advice -----
    rows = [(r, a) for r in games for a in r.advice]
    verdicts = Counter(a["verdict"] for _, a in rows)
    by_kind: dict[str, Counter] = defaultdict(Counter)
    for _, a in rows:
        by_kind[a["kind"]][a["verdict"]] += 1
    scored = [advice_correct(a) for _, a in rows]
    reviewed = [a for _, a in rows if a.get("review")]
    review_c = Counter(a["review"]["better"] for a in reviewed)
    # win rate by how closely you followed
    per_game = []
    for r in games:
        f = sum(1 for a in r.advice if a["verdict"] == "followed")
        d = sum(1 for a in r.advice if a["verdict"] == "different")
        if f + d >= 3 and r.result in ("win", "loss"):
            per_game.append((f / (f + d), r.result == "win"))
    hi = [w for share, w in per_game if share >= 0.75]
    lo = [w for share, w in per_game if share < 0.75]
    return {
        "games": len(games), "graded": len(graded), "clear": len(clear), "known": len(known),
        "off_meta": len(off), "unclear": len(graded) - len(clear),
        "right_at_known": right_at(known), "right_at_all": right_at(clear),
        "top3_at_known": right_at(known, "top3_at"),
        "first_right_known": (sum(1 for r in known if r.guess.get("first_guess_right")), len(known)),
        "final_right_known": (sum(1 for r in known if r.guess.get("final_right")), len(known)),
        "median_locked": statistics.median(locked) if locked else None,
        "never_locked": sum(1 for r in known if not r.guess.get("locked_turn")),
        "by_archetype": {k: {"games": len(v),
                             "right_t4": (sum(1 for r in v if r.guess["right_at"].get("4")),
                                          sum(1 for r in v if r.guess["right_at"].get("4") is not None)),
                             "median_locked": statistics.median([r.guess["locked_turn"] for r in v
                                                                 if r.guess.get("locked_turn")] or [0]) or None}
                         for k, v in sorted(by_arch.items(), key=lambda kv: -len(kv[1]))},
        "advice_total": len(rows), "verdicts": dict(verdicts),
        "by_kind": {k: dict(v) for k, v in by_kind.items()},
        "correct": (sum(1 for s in scored if s), sum(1 for s in scored if s is not None)),
        "reviewed": len(reviewed), "review": dict(review_c),
        "win_followed": (sum(hi), len(hi)), "win_not_followed": (sum(lo), len(lo)),
        "advice_games": sum(1 for r in games if r.advice),
    }


def render(games: list[AccuracyGame], name_of_meta: str = "") -> str:
    s = summarize(games)
    L: list[str] = []
    L.append("# Deck guesser and play advisor accuracy\n")
    L.append(f"Lifetime history: {s['games']} games. Made {time.strftime('%Y-%m-%d %H:%M')}"
             + (f", meta: {name_of_meta}" if name_of_meta else "") + ".\n")

    L.append("## Opponent deck guesser\n")
    L.append(f"Graded {s['graded']} finished games. The final call was clear in {s['clear']} "
             f"({s['known']} known meta decks, {s['off_meta']} off-meta), unclear in {s['unclear']} "
             "(too few cards seen or the guesser stayed unsure).\n")
    if s["known"]:
        L.append("How often the top guess was right by the end of each turn, for games against a "
                 "known meta deck (turn 4 = both players have had two turns):\n")
        L.append("| Turn | Top pick right | Right deck in top 3 | Top pick right, incl. off-meta games |")
        L.append("|---|---|---|---|")
        for t in CHECK_TURNS:
            a, b = s["right_at_known"][t]
            e, f = s["top3_at_known"][t]
            c, d = s["right_at_all"][t]
            if b or d:
                L.append(f"| {t} | {_pct(a, b)} | {_pct(e, f)} | {_pct(c, d)} |")
        L.append("")
        fr, n = s["first_right_known"]
        L.append(f"- First guess (from the first card seen) right: {_pct(fr, n)}")
        if s["median_locked"] is not None:
            L.append(f"- Settled on the right deck for good by turn {s['median_locked']:g} (median)")
        L.append("")
        L.append("| Opponent deck | Games | Right by turn 4 | Locked by turn (median) |")
        L.append("|---|---|---|---|")
        for k, v in s["by_archetype"].items():
            a, b = v["right_t4"]
            ml = v["median_locked"]
            L.append(f"| {k} | {v['games']} | {_pct(a, b)} | {format(ml, 'g') if ml else '-'} |")
        L.append("")

    L.append("## Play advisor\n")
    if not s["advice_total"]:
        L.append("No suggestions logged yet. The panel writes each suggestion to the advice journal "
                 "while `mtgbot-gui --watch --advise` runs; games played from now on will show up here.\n")
    else:
        v = s["verdicts"]
        f, d = v.get("followed", 0), v.get("different", 0)
        L.append(f"{s['advice_total']} suggestions matched to decisions in {s['advice_games']} games: "
                 f"you followed {f}, played something else {d}, "
                 f"{v.get('unclear', 0)} couldn't be compared from the wording, "
                 f"{v.get('late', 0)} arrived after you had already acted.\n")
        L.append(f"- **Followed**: {_pct(f, f + d)} of suggestions that could be compared")
        c, n = s["correct"]
        L.append(f"- **Correct** (followed, or judged at least as good as your play in review): {_pct(c, n)}"
                 + ("" if s["reviewed"] else " (no reviews yet, so this equals Followed; run with --review)"))
        if s["reviewed"]:
            r = s["review"]
            L.append(f"- Review of {s['reviewed']} plays where you went your own way: suggestion better "
                     f"{r.get('suggested', 0)}, yours better {r.get('yours', 0)}, about the same {r.get('same', 0)}")
        a, b = s["win_followed"]
        c2, d2 = s["win_not_followed"]
        if b or d2:
            L.append(f"- Win rate when you followed 75%+ of advice: {_pct(a, b)}; otherwise: {_pct(c2, d2)} "
                     "(games with 3+ comparable suggestions; small samples swing a lot)")
        L.append("")
        L.append("| Decision | Followed | Different | Unclear | Late |")
        L.append("|---|---|---|---|---|")
        for k, cnt in sorted(s["by_kind"].items(), key=lambda kv: -sum(kv[1].values())):
            L.append(f"| {k} | {cnt.get('followed', 0)} | {cnt.get('different', 0)} | "
                     f"{cnt.get('unclear', 0)} | {cnt.get('late', 0)} |")
        L.append("")
        recent = [(r, a) for r in games for a in r.advice if a["verdict"] == "different"][-10:]
        if recent:
            L.append("Latest plays where you went your own way:\n")
            for r, a in reversed(recent):
                rv = a.get("review") or {}
                tail = f" Review: {rv['better']}." if rv.get("better") else ""
                L.append(f"- {r.opponent or '?'} g{r.game_number} T{a['turn']} ({a['kind']}): suggested "
                         f"\"{a['play']}\", you: {a['did']} ({r.result}).{tail}")
            L.append("")

    L.append("## Recent games\n")
    for r in [x for x in games if x.result != "unfinished"][-15:][::-1]:
        g = r.guess or {}
        when = time.strftime("%m-%d %H:%M", time.localtime(r.started_ms / 1000)) if r.started_ms else "?"
        t4 = g.get("right_at", {}).get("4")
        mark = "-" if t4 is None else ("right" if t4 else "wrong")
        clear = "" if g.get("settled") else " (unclear)"
        fol = sum(1 for a in r.advice if a["verdict"] == "followed")
        cmp_ = sum(1 for a in r.advice if a["verdict"] in ("followed", "different"))
        adv = f", advice followed {fol}/{cmp_}" if cmp_ else ""
        L.append(f"- {when} vs {r.opponent or '?'} g{r.game_number}, {r.result}: "
                 f"{g.get('answer') or '?'}{clear}, guess at T4 {mark}{adv}")
    L.append("")

    L.append("## How this is scored\n")
    L.append(f"- **Deck guess**: Arena never shows the opponent's whole list, so the answer is what the "
             f"guesser concludes from every card the opponent showed in the match (all games), or a deck "
             f"name you set with `mtgbot-accuracy --label`. A game counts only when that call is clear: "
             f"{SETTLED_P:.0%}+ sure with {MIN_CARDS}+ different cards seen. Each game is graded once with "
             f"the meta of that day and keeps its grade (`--regrade` redoes them all).")
    L.append("- **Followed**: you made the suggested play: same spell or land, same attackers or "
             "blockers, keep vs mulligan, same target. Order differences count as followed.")
    L.append("- **Correct**: followed, or you did something else and the after-game review (the local "
             "model with thinking on) judged the suggestion at least as good. A second opinion, not "
             "ground truth.")
    return "\n".join(L) + "\n"
