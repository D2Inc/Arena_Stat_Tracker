"""Build a recap of the games you played in one period (a day, a week, any date range).

Reads only the saved histories: the shuffle history (``shuffle\\games.json``: every game you
played, with hands, draws, rank and streaks) and, when present, the accuracy history
(``accuracy\\games.json``: your Arena deck name, the deck guesser's call for the opponent,
cards they showed, turns). Both hold your own games only; contributed logs and Untapped data
live elsewhere and are never mixed in. Free: no Claude, no web.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Optional

from ..shuffle.analyze import _draw_land_sums, _kept_lands, game_flags, opener_dist
from ..shuffle.collect import GameRecord

UNCLEAR = "Unclear (too few cards seen)"
OFF_META = "Off-meta deck"
RANKS = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Mythic"]


def local_day(ms: Optional[int]) -> Optional[dt.date]:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000).date()


def week_of(day: dt.date) -> tuple[dt.date, dt.date]:
    """Monday..Sunday week that holds ``day``."""
    start = day - dt.timedelta(days=day.weekday())
    return start, start + dt.timedelta(days=6)


@dataclass
class Period:
    start: dt.date
    end: dt.date              # inclusive
    label: str

    def holds(self, ms: Optional[int]) -> bool:
        d = local_day(ms)
        return d is not None and self.start <= d <= self.end

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def day_period(day: dt.date) -> Period:
    return Period(day, day, day.strftime("%A %b %d, %Y").replace(" 0", " "))


def week_period(day: dt.date) -> Period:
    s, e = week_of(day)
    return Period(s, e, f"Week of {s.strftime('%b %d').replace(' 0', ' ')} - {e.strftime('%b %d, %Y').replace(' 0', ' ')}")


def _rank_value(rank: str) -> Optional[float]:
    """'Gold 3' -> comparable number (higher = better). Mythic counts as the top tier."""
    if not rank:
        return None
    parts = rank.split()
    if parts[0] not in RANKS:
        return None
    tier = RANKS.index(parts[0]) * 4
    if parts[0] == "Mythic":
        return tier + 4
    try:
        return tier + (4 - int(parts[1]))
    except (IndexError, ValueError):
        return float(tier)


def _wl(recs) -> dict:
    w = sum(1 for r in recs if r.result == "win")
    l = sum(1 for r in recs if r.result == "loss")
    return {"wins": w, "losses": l, "games": w + l, "winrate": (w / (w + l)) if w + l else None}


def _streaks(results: list[str]) -> tuple[int, int]:
    best_w = best_l = cur_w = cur_l = 0
    for x in results:
        if x == "win":
            cur_w, cur_l = cur_w + 1, 0
        elif x == "loss":
            cur_l, cur_w = cur_l + 1, 0
        best_w, best_l = max(best_w, cur_w), max(best_l, cur_l)
    return best_w, best_l


def _opp_deck(a) -> str:
    g = getattr(a, "guess", None) or {}
    if not g.get("answer") or not g.get("settled"):
        return UNCLEAR
    from ..guesser.guess import OTHER
    return OFF_META if g["answer"] == OTHER else g["answer"]


def _my_deck(a) -> str:
    if a.my_deck_name:
        return a.my_deck_name
    arch = (a.my_archetype or {}).get("name")
    return f"Unnamed {arch}" if arch else "Unnamed deck"


def recap(games: list[GameRecord], period: Period, acc_games: Optional[list] = None,
          lifetime: Optional[list[GameRecord]] = None) -> dict:
    """All the numbers for one period. ``lifetime`` (all games) gives the 'vs your usual' lines."""
    recs = sorted((r for r in games if period.holds(r.started_ms) and r.result in ("win", "loss", "draw")),
                  key=lambda r: (r.started_ms or 0, r.game_number))
    acc = {(a.match_id, a.game_number): a for a in (acc_games or [])}
    out: dict = {"period": {"start": period.start.isoformat(), "end": period.end.isoformat(),
                            "label": period.label, "days": period.days}}
    out["record"] = _wl(recs)
    out["ranked_games"] = sum(1 for r in recs if r.ranked)
    if not recs:
        return out
    life = [r for r in (lifetime or []) if r.result in ("win", "loss")]
    out["lifetime"] = _wl(life) if life else None

    # Play / draw
    out["on_play"] = _wl([r for r in recs if r.on_play is True])
    out["on_draw"] = _wl([r for r in recs if r.on_play is False])

    # Mulligans
    mull = [r for r in recs if r.mulligans > 0]
    out["mulligans"] = {"games": len(mull), "total": sum(r.mulligans for r in recs), **{
        "record": _wl(mull)}, "kept_seven": _wl([r for r in recs if r.mulligans == 0])}

    # Opening hands: lands in the first 7 dealt vs a fair shuffle
    seen = exp = 0.0
    n7 = 0
    for r in recs:
        if r.hands and r.hands[0].lands >= 0 and len(r.hands[0].cards) == 7:
            d = opener_dist(r, 0)
            if d:
                seen += r.hands[0].lands
                exp += sum(i * p for i, p in enumerate(d))
                n7 += 1
    out["opening_hands"] = {"hands": n7, "avg_lands": seen / n7 if n7 else None,
                            "fair_avg": exp / n7 if n7 else None}
    by_lands = defaultdict(list)
    for r in recs:
        kl = _kept_lands(r)
        if kl is not None:
            by_lands[kl].append(r)
    out["kept_lands"] = {str(k): _wl(v) for k, v in sorted(by_lands.items())}

    # Draws: lands drawn vs fair, flood / screw / odd games
    o, e, v, n = _draw_land_sums(recs)
    out["draws"] = {"draws": n, "lands": o, "fair_lands": e, "sd": v ** 0.5}
    flags = [(r, game_flags(r)) for r in recs]
    for key in ("flood", "screw", "odd"):
        judged = [(r, f) for r, f in flags if f[key] is not None]
        hit = [r for r, f in judged if f[key]]
        out[key] = {"count": len(hit), "judged": len(judged),
                    "fair": sum(f["p_" + key] for _, f in judged), "record": _wl(hit)}

    # Streaks and rank
    bw, bl = _streaks([r.result for r in recs])
    out["streaks"] = {"best_win": bw, "worst_loss": bl}
    ranked = [r for r in recs if r.rank]
    if ranked:
        first, last = ranked[0].rank, ranked[-1].rank
        vals = [(v, r.rank) for r in ranked if (v := _rank_value(r.rank)) is not None]
        out["rank"] = {"start": first, "end": last, "peak": max(vals)[1] if vals else last,
                       "moved": (_rank_value(last) or 0) - (_rank_value(first) or 0)}

    # Time played
    t0, t1 = recs[0].started_ms, recs[-1].started_ms
    out["time"] = {"first": t0, "last": t1, "active_days": len({local_day(r.started_ms) for r in recs})}
    hours = Counter(dt.datetime.fromtimestamp(r.started_ms / 1000).hour for r in recs if r.started_ms)
    out["by_hour"] = {str(h): _wl([r for r in recs if r.started_ms and
                                   dt.datetime.fromtimestamp(r.started_ms / 1000).hour == h]) for h in sorted(hours)}

    # Per day (for weeks)
    if period.days > 1:
        days = defaultdict(list)
        for r in recs:
            days[local_day(r.started_ms).isoformat()].append(r)
        out["by_day"] = {d: _wl(v) for d, v in sorted(days.items())}

    # Decks: mine and theirs (accuracy history, when the game is in it)
    pairs = [(r, acc.get((r.match_id, r.game_number))) for r in recs]
    known = [(r, a) for r, a in pairs if a is not None]
    out["matched_to_deck_data"] = len(known)
    if known:
        mine, theirs, vs = defaultdict(list), defaultdict(list), defaultdict(list)
        cards, opp_names = Counter(), set()
        turns = []
        for r, a in known:
            mine[_my_deck(a)].append(r)
            od = _opp_deck(a)
            theirs[od].append(r)
            vs[(_my_deck(a), od)].append(r)
            for name in a.final_seen:
                cards[name] += 1
            if a.opponent:
                opp_names.add(a.opponent)
            if a.turns:
                turns.append((a.turns, r, a))
        out["my_decks"] = {k: _wl(v) for k, v in sorted(mine.items(), key=lambda kv: -len(kv[1]))}
        out["opp_decks"] = {k: _wl(v) for k, v in sorted(theirs.items(), key=lambda kv: -len(kv[1]))}
        basics = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}
        out["opp_cards"] = [(c, k) for c, k in cards.most_common(40) if c not in basics][:10]
        out["opponents"] = len(opp_names)
        if turns:
            wins = [t for t in turns if t[1].result == "win"]
            fast = min(wins, key=lambda t: t[0]) if wins else None
            long_ = max(turns, key=lambda t: t[0])
            out["fastest_win"] = {"turns": fast[0], "vs": _opp_deck(fast[2])} if fast else None
            out["longest_game"] = {"turns": long_[0], "vs": _opp_deck(long_[2]), "result": long_[1].result}
            out["avg_turns"] = sum(t[0] for t in turns) / len(turns)
    out["headlines"] = headlines(out)
    return out


def _pct(x: Optional[float]) -> str:
    return "-" if x is None else f"{round(100 * x)}%"


def headlines(s: dict) -> list[str]:
    """The few lines most worth saying out loud, most striking first."""
    lines: list[tuple[float, str]] = []
    rec = s["record"]
    if not rec["games"]:
        return []
    first = f"Went {rec['wins']}-{rec['losses']} ({_pct(rec['winrate'])}) over {rec['games']} games."
    life = s.get("lifetime")
    if life and life["winrate"] is not None and rec["winrate"] is not None and rec["games"] >= 5:
        diff = rec["winrate"] - life["winrate"]
        if abs(diff) >= 0.08:
            word = "above" if diff > 0 else "below"
            lines.append((6 + abs(diff) * 10, f"That's {round(abs(diff) * 100)} points {word} my lifetime {_pct(life['winrate'])}."))
    p, d = s.get("on_play", {}), s.get("on_draw", {})
    if p.get("games", 0) >= 3 and d.get("games", 0) >= 3:
        gap = (p["winrate"] or 0) - (d["winrate"] or 0)
        if abs(gap) >= 0.2:
            lines.append((5 + abs(gap) * 5, f"On the play {_pct(p['winrate'])}, on the draw {_pct(d['winrate'])}."))
    dr = s.get("draws", {})
    if dr.get("draws", 0) >= 20 and dr.get("sd"):
        z = (dr["lands"] - dr["fair_lands"]) / dr["sd"]
        if abs(z) >= 1.5:
            word = "more" if z > 0 else "fewer"
            lines.append((5 + abs(z), f"Drew {round(dr['lands'])} lands vs {dr['fair_lands']:.0f} a fair shuffle expects ({word} than usual)."))
    for key, word in (("flood", "flooded"), ("screw", "mana-screwed")):
        f = s.get(key) or {}
        if f.get("count", 0) >= 2 and f["count"] >= 1.8 * max(f["fair"], 0.5):
            lines.append((6, f"Got {word} in {f['count']} games (a fair shuffle averages {f['fair']:.1f})."))
    st = s.get("streaks", {})
    if st.get("best_win", 0) >= 4:
        lines.append((4 + st["best_win"] / 2, f"Best win streak: {st['best_win']} in a row."))
    if st.get("worst_loss", 0) >= 4:
        lines.append((4 + st["worst_loss"] / 2, f"Worst skid: {st['worst_loss']} losses in a row."))
    m = s.get("mulligans", {})
    if m.get("games", 0) >= 3:
        lines.append((3, f"Mulliganed {m['games']} times and went {m['record']['wins']}-{m['record']['losses']} in those games."))
    rk = s.get("rank")
    if rk and rk["start"] != rk["end"]:
        word = "Climbed" if rk["moved"] > 0 else "Dropped"
        lines.append((5 + abs(rk["moved"]), f"{word} from {rk['start']} to {rk['end']}."))
    od = {k: v for k, v in (s.get("opp_decks") or {}).items() if k not in (UNCLEAR, OFF_META)}
    if od:
        top, r = next(iter(od.items()))
        if r["games"] >= 3:
            lines.append((4, f"Most-faced deck: {top} ({r['games']} games, went {r['wins']}-{r['losses']})."))
        worst = [(k, v) for k, v in od.items() if v["games"] >= 2 and v["wins"] == 0]
        if worst:
            k, v = max(worst, key=lambda kv: kv[1]["games"])
            lines.append((5, f"Nemesis: {k}, 0-{v['losses']}."))
    fw = s.get("fastest_win")
    if fw and fw["turns"] <= 10:
        lines.append((3, f"Fastest win: {fw['turns']} turns (both players' turns) vs {fw['vs']}."))
    lines.sort(key=lambda t: -t[0])
    return [first] + [t for _, t in lines[:5]]
