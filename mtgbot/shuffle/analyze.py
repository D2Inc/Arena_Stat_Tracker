"""Compare recorded games against what a fair shuffle would produce.

Every check is "observed vs. expected under a fair shuffle", where the expectation is
worked out exactly for each game from its own deck, so decks of different sizes and land
counts mix fine. Then the same checks are repeated for games grouped by how many matches
in a row I had just won.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import stats
from .collect import GameRecord, replay_library

HOT_STREAK = 5      # provisional "hot streak" cutoff; the streak scan tests every cutoff


def make_buckets(hot: int = HOT_STREAK) -> list[tuple[str, int, int]]:
    """Groups by match wins in a row going in: 0, two middle ranges, and ``hot``+."""
    hot = max(1, hot)
    out = [("after a loss / first match", 0, 0)]
    mid = (hot - 1) // 2
    for lo, hi in ((1, mid), (mid + 1, hot - 1)):
        if lo <= hi:
            out.append((f"after {lo} win{'s' if hi > 1 else ''} in a row" if lo == hi
                        else f"after {lo}-{hi} wins in a row", lo, hi))
    out.append((f"after {hot}+ wins in a row", hot, 10**9))
    return out


BUCKETS = make_buckets()
SCREW_DRAWS = 4      # "missed land drops": fewer than 4 lands among kept hand + first 4 draws
FLOOD_DRAWS = 6      # "flooded": 5+ lands among the first 6 draws
ODD_TAIL = 0.025     # "odd draws": land count in the outer 2.5% at either end
ODD_MIN_DRAWS = 3    # fair draws needed before the draw run is judged


def bucket_of(r: GameRecord, buckets=BUCKETS) -> str:
    for name, lo, hi in buckets:
        if lo <= r.win_streak_in <= hi:
            return name
    return buckets[-1][0]


def opener_dist(r: GameRecord, hand_index: int) -> Optional[list[float]]:
    """Fair-shuffle land-count distribution for one dealt hand."""
    if r.deck_lands < 0 or not r.deck:
        return None
    n = len(r.deck)
    if r.best_of == 1 and r.game_number == 1 and hand_index == 0:
        return stats.smoothed_opener_dist(n, r.deck_lands, 7)
    return stats.hypergeom_dist(n, r.deck_lands, 7)


@dataclass
class Check:
    key: str
    title: str
    what: str                 # plain description of the measurement
    n: int = 0
    observed: float = 0.0
    expected: float = 0.0
    z: float = 0.0
    p: float = 1.0
    unit: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def enough(self) -> bool:
        return self.n >= 20

    def verdict(self) -> str:
        if self.n == 0:
            return "no data"
        if not self.enough:
            return "too few to judge"
        if self.p < 0.01:
            return "UNUSUAL (would happen by chance less than 1 in 100)"
        if self.p < 0.05:
            return "a bit unusual (less than 1 in 20 by chance)"
        return "normal for a fair shuffle"

    def to_dict(self) -> dict:
        return {"key": self.key, "title": self.title, "what": self.what, "n": self.n,
                "observed": self.observed, "expected": self.expected, "z": self.z, "p": self.p,
                "verdict": self.verdict(), **self.extra}


def _from(c: Check, res: dict) -> Check:
    c.n, c.observed, c.expected, c.z, c.p = res["n"], res["observed"], res["expected"], res["z"], res["p"]
    c.extra["sd"] = res.get("sd", 0.0)
    return c


def _kept_lands(r: GameRecord) -> Optional[int]:
    k = r.kept
    if k is None or k.lands < 0 or len(k.cards) != 7:
        return None
    if r.bottomed_lands < 0 or len(r.bottomed) != r.mulligans:
        return None
    return k.lands - r.bottomed_lands


def _extreme(dist: list[float], x: int) -> bool:
    """True when ``x`` sits in either far tail: that few or that many at most ODD_TAIL likely."""
    return min(sum(dist[:x + 1]), sum(dist[x:])) <= ODD_TAIL


def _extreme_mass(dist: list[float]) -> float:
    """How often a fair shuffle lands in either far tail (just under 2 x ODD_TAIL)."""
    return sum(p for x, p in enumerate(dist) if _extreme(dist, x))


def game_flags(r: GameRecord) -> dict:
    """Per game: flooded, screwed, odd draws (True/False, None = can't tell) and the chance
    of each under a fair shuffle, given the same deck (and, for flood/screw, the kept hand).

    - screw: fewer than 4 lands in the kept hand plus the first 4 draws
    - flood: 5 or more lands in the first 6 draws
    - odd: an opening hand or the run of fair draws has a land count in the outer 2.5% at
      either end of what a fair shuffle gives (so about 1 game in 10-15 is odd by chance)
    """
    out = {"screw": None, "flood": None, "odd": None, "p_screw": 0.0, "p_flood": 0.0, "p_odd": 0.0}
    first = r.draws[:FLOOD_DRAWS]
    if first and first[0].fair and first[0].lib_lands >= 0:
        size, lands = first[0].lib_size, first[0].lib_lands
        kl = _kept_lands(r)
        if len(first) >= SCREW_DRAWS and all(d.fair and d.is_land is not None for d in first[:SCREW_DRAWS]) \
                and kl is not None:
            need = max(0, 4 - kl)
            dist = stats.hypergeom_dist(size, lands, SCREW_DRAWS)
            out["p_screw"] = sum(dist[:need])
            out["screw"] = sum(d.is_land for d in first[:SCREW_DRAWS]) < need
        if len(first) >= FLOOD_DRAWS and all(d.fair and d.is_land is not None for d in first):
            dist = stats.hypergeom_dist(size, lands, FLOOD_DRAWS)
            out["p_flood"] = sum(dist[5:])
            out["flood"] = sum(d.is_land for d in first) >= 5

    odd, calm = False, 1.0
    judged = False
    for i, h in enumerate(r.hands):
        dist = opener_dist(r, i)
        if dist is None or h.lands < 0 or len(h.cards) != 7:
            continue
        judged = True
        odd |= _extreme(dist, h.lands)
        calm *= 1 - _extreme_mass(dist)
    run = []
    for d in r.draws:
        if not d.fair or d.is_land is None or d.lib_lands < 0 or d.lib_size <= 0:
            break
        run.append(d)
    if len(run) >= ODD_MIN_DRAWS:
        dist = stats.hypergeom_dist(run[0].lib_size, run[0].lib_lands, len(run))
        judged = True
        odd |= _extreme(dist, sum(d.is_land for d in run))
        calm *= 1 - _extreme_mass(dist)
    if judged:
        out["odd"], out["p_odd"] = odd, 1 - calm
    return out


def tally(recs: list[GameRecord]) -> dict:
    """Running counts for the side panel: finished games flooded / screwed / odd, each with
    how many a fair shuffle would give on average for the same games."""
    done = [r for r in recs if r.result in ("win", "loss", "draw")]
    out: dict = {"games": len(done)}
    flags = [game_flags(r) for r in done]
    for key in ("flood", "screw", "odd"):
        judged = [f for f in flags if f[key] is not None]
        count = sum(1 for f in judged if f[key])
        expected = sum(f["p_" + key] for f in judged)
        res = stats.poisson_binomial_test([int(f[key]) for f in judged], [f["p_" + key] for f in judged])
        out[key] = {"count": count, "judged": len(judged), "expected": expected,
                    "p": res.get("p", 1.0) if judged else 1.0}
    return out


def checks_for(recs: list[GameRecord]) -> list[Check]:
    out: list[Check] = []

    # 1. Opening hands: lands in every 7-card hand Arena dealt.
    vals, bad_o, bad_p = [], [], []
    for r in recs:
        for i, h in enumerate(r.hands):
            d = opener_dist(r, i)
            if d is None or h.lands < 0 or len(h.cards) != 7:
                continue
            m, v = stats.mean_var(d)
            vals.append((h.lands, m, v))
            bad_o.append(1 if h.lands <= 1 or h.lands >= 6 else 0)
            bad_p.append(sum(d[:2]) + sum(d[6:]))
    res = stats.sum_test(vals)
    c = _from(Check("opener_lands", "Lands in opening hands",
                    "total lands across every 7-card hand dealt (mulligans included)"), res)
    c.unit = "lands"
    out.append(c)
    out.append(_from(Check("opener_bad", "Unkeepable opening hands",
                           "hands with 0-1 or 6-7 lands"), stats.poisson_binomial_test(bad_o, bad_p)))

    # 2. Every fair draw: was it a land as often as the library's land share says?
    o, p = [], []
    early_o, early_p, late_o, late_p = [], [], [], []
    for r in recs:
        for d in r.draws:
            if not d.fair or d.lib_lands < 0 or d.is_land is None or d.lib_size <= 0:
                continue
            q = d.lib_lands / d.lib_size
            o.append(int(d.is_land))
            p.append(q)
            (early_o if d.index <= 4 else late_o).append(int(d.is_land))
            (early_p if d.index <= 4 else late_p).append(q)
    c = _from(Check("draw_lands", "Lands among drawn cards",
                    "each draw compared with the share of lands left in the library"),
              stats.poisson_binomial_test(o, p))
    c.unit = "lands"
    c.extra["land_rate"] = (sum(o) / len(o)) if o else None
    c.extra["fair_rate"] = (sum(p) / len(p)) if p else None
    c.extra["draws_needed_5pt"] = stats.needed_trials(c.extra["fair_rate"] or 0.4, 0.05)
    c.extra["draws_needed_10pt"] = stats.needed_trials(c.extra["fair_rate"] or 0.4, 0.10)
    out.append(c)
    out.append(_from(Check("draw_lands_early", "Lands in the first 4 draws",
                           "same, for draws 1-4 only"), stats.poisson_binomial_test(early_o, early_p)))
    out.append(_from(Check("draw_lands_late", "Lands in draws 5 and later",
                           "same, for draw 5 onward"), stats.poisson_binomial_test(late_o, late_p)))

    # 3. Missed land drops and flooding, given the hand I kept (same rules as the panel tally).
    screw_o, screw_p, flood_o, flood_p = [], [], [], []
    for r in recs:
        f = game_flags(r)
        if f["screw"] is not None:
            screw_o.append(int(f["screw"]))
            screw_p.append(f["p_screw"])
        if f["flood"] is not None:
            flood_o.append(int(f["flood"]))
            flood_p.append(f["p_flood"])
    out.append(_from(Check("screw", "Stuck on lands",
                           "games with fewer than 4 lands in the kept hand plus first 4 draws"),
                     stats.poisson_binomial_test(screw_o, screw_p)))
    out.append(_from(Check("flood", "Flooded",
                           "games where 5 or more of the first 6 draws were lands"),
                     stats.poisson_binomial_test(flood_o, flood_p)))

    # 4. Card by card: does any card show up more or less than its copies say?
    observed: Counter = Counter()
    expected: Counter = Counter()

    def note(pool: Counter, size: int, grp: int) -> None:
        for g, cnt in pool.items():
            if cnt > 0:
                expected[g] += cnt / size
        observed[grp] += 1

    for r in recs:
        if not r.hands or len(r.hands[-1].cards) != 7:
            continue
        replay_library(r.deck, r.hands[-1].cards, r.bottomed, [tuple(x) for x in r.library_log],
                       lambda g: None, on_fair_draw=note)
    keys = sorted(expected)
    chi = stats.chi_square([observed[k] for k in keys], [expected[k] for k in keys])
    c = Check("cards", "Which cards get drawn",
              "each card's draws vs. its share of the library (chi-square)",
              n=sum(observed.values()), observed=chi["chi2"], expected=chi["df"], p=chi["p"])
    c.extra["df"] = chi["df"]
    devs = sorted(((observed[k] - expected[k], k) for k in keys), reverse=True)
    c.extra["most_over"] = [(k, observed[k], round(expected[k], 1)) for d, k in devs[:3] if d > 0]
    c.extra["most_under"] = [(k, observed[k], round(expected[k], 1)) for d, k in devs[::-1][:3] if d < 0]
    out.append(c)

    # 5. Mulligans (not a shuffle test by itself: depends on my keep choices).
    games = [r for r in recs if r.hands]
    c = Check("mulligans", "Mulligan rate", "games where I mulliganed at least once",
              n=len(games), observed=sum(1 for r in games if r.mulligans))
    out.append(c)
    return out


def _matches(recs: list[GameRecord]) -> list[GameRecord]:
    seen: dict[str, GameRecord] = {}
    for r in recs:
        seen.setdefault(r.match_id, r)
    return [r for r in seen.values() if r.match_result in ("win", "loss")]


def win_rates(recs: list[GameRecord], buckets=BUCKETS) -> list[dict]:
    """Match win rate by streak going in (matchmaking, not the shuffler, decides opponents)."""
    matches = _matches(recs)
    rows = []
    for name, lo, hi in buckets:
        inside = [r for r in matches if lo <= r.win_streak_in <= hi]
        outside = [r for r in matches if not lo <= r.win_streak_in <= hi]
        w1 = sum(r.match_result == "win" for r in inside)
        w2 = sum(r.match_result == "win" for r in outside)
        t = stats.two_proportion(w1, len(inside), w2, len(outside))
        rows.append({"bucket": name, "matches": len(inside), "wins": w1,
                     "rate": w1 / len(inside) if inside else None,
                     "others_rate": w2 / len(outside) if outside else None, **t})
    return rows


def _draw_land_sums(recs: list[GameRecord]) -> tuple[float, float, float, int]:
    """(observed lands, expected lands, variance, draws) over fair draws."""
    o = e = v = 0.0
    n = 0
    for r in recs:
        for d in r.draws:
            if d.fair and d.lib_lands >= 0 and d.is_land is not None and d.lib_size > 0:
                q = d.lib_lands / d.lib_size
                o += d.is_land
                e += q
                v += q * (1 - q)
                n += 1
    return o, e, v, n


def play_draw(recs: list[GameRecord]) -> list[dict]:
    """Going first vs. second: game win rate, mulligans, and the land checks."""
    rows = []
    games = [r for r in recs if r.result in ("win", "loss")]
    for label, flag in (("on the play (going first)", True), ("on the draw (going second)", False)):
        inside = [r for r in games if r.on_play is flag]
        other = [r for r in games if r.on_play is (not flag)]
        w1 = sum(r.result == "win" for r in inside)
        w2 = sum(r.result == "win" for r in other)
        o, e, v, n = _draw_land_sums(inside)
        z = stats.z_from(o, e, v)
        checks = {c.key: c for c in checks_for(inside)}
        rows.append({"label": label, "games": len(inside), "wins": w1,
                     "rate": w1 / len(inside) if inside else None,
                     "vs_other_p": stats.two_proportion(w1, len(inside), w2, len(other))["p"],
                     "mulligan_rate": (sum(1 for r in inside if r.mulligans) / len(inside)) if inside else None,
                     "draws": n, "lands_drawn": o, "lands_expected": e, "lands_p": stats.two_sided_p(z),
                     "screw": checks["screw"], "flood": checks["flood"], "opener": checks["opener_lands"]})
    return rows


def streak_scan(recs: list[GameRecord], max_k: int = 10) -> dict:
    """Let the data pick the cutoff: every streak length, and every "k or more wins" split.

    For each exact streak length: games, match win rate, lands drawn vs. fair. For each
    cutoff k: are the draws in games after k+ wins off from fair, and is the win rate
    after k+ wins different from the rest? p-values are also given Bonferroni-adjusted for
    trying every k, which is the honest number to look at when hunting for a cutoff.
    """
    longest = max((r.win_streak_in for r in recs), default=0)
    top = max(1, min(max_k, longest))
    lengths = []
    matches = _matches(recs)
    for k in range(0, top + 1):
        grp = [r for r in recs if (r.win_streak_in == k if k < top else r.win_streak_in >= k)]
        ms = [r for r in matches if (r.win_streak_in == k if k < top else r.win_streak_in >= k)]
        o, e, v, n = _draw_land_sums(grp)
        lengths.append({"streak": f"{k}+" if k == top and longest > top else str(k), "games": len(grp),
                        "matches": len(ms), "wins": sum(r.match_result == "win" for r in ms),
                        "draws": n, "lands_drawn": o, "lands_expected": e,
                        "p": stats.two_sided_p(stats.z_from(o, e, v))})
    cutoffs = []
    tries = max(1, top)
    for k in range(1, top + 1):
        hot = [r for r in recs if r.win_streak_in >= k]
        o, e, v, n = _draw_land_sums(hot)
        p_draw = stats.two_sided_p(stats.z_from(o, e, v))
        mh = [r for r in matches if r.win_streak_in >= k]
        mc = [r for r in matches if r.win_streak_in < k]
        wh = sum(r.match_result == "win" for r in mh)
        wc = sum(r.match_result == "win" for r in mc)
        p_win = stats.two_proportion(wh, len(mh), wc, len(mc))["p"]
        cutoffs.append({"k": k, "games": len(hot), "draws": n, "lands_drawn": o, "lands_expected": e,
                        "p_draws": p_draw, "p_draws_adj": min(1.0, p_draw * tries),
                        "matches": len(mh), "win_rate": wh / len(mh) if mh else None,
                        "win_rate_rest": wc / len(mc) if mc else None,
                        "p_win": p_win, "p_win_adj": min(1.0, p_win * tries)})
    best = min(cutoffs, key=lambda c: c["p_draws"], default=None)
    return {"lengths": lengths, "cutoffs": cutoffs, "longest": longest,
            "strongest": best, "tries": tries}


@dataclass
class Analysis:
    games: int
    matches: int
    overall: list[Check]
    by_bucket: dict[str, list[Check]]
    win_rates: list[dict]
    skipped: Counter
    ranked_only: bool = False
    buckets: list = field(default_factory=lambda: BUCKETS)
    hot: int = HOT_STREAK
    play_draw: list = field(default_factory=list)
    scan: dict = field(default_factory=dict)


def analyze(recs: list[GameRecord], only: Optional[Callable[[GameRecord], bool]] = None,
            hot: int = HOT_STREAK) -> Analysis:
    skipped: Counter = Counter()
    usable = []
    for r in recs:
        if only and not only(r):
            skipped["filtered out"] += 1
            continue
        if not r.hands:
            skipped["no opening hand in log"] += 1
            continue
        if r.deck_lands < 0:
            skipped["deck card types unknown"] += 1
        usable.append(r)
    buckets = make_buckets(hot)
    groups: dict[str, list[GameRecord]] = defaultdict(list)
    for r in usable:
        groups[bucket_of(r, buckets)].append(r)
    return Analysis(
        games=len(usable), matches=len({r.match_id for r in usable}),
        overall=checks_for(usable),
        by_bucket={name: checks_for(groups.get(name, [])) for name, _, _ in buckets},
        win_rates=win_rates(usable, buckets), skipped=skipped,
        buckets=buckets, hot=hot, play_draw=play_draw(usable), scan=streak_scan(usable))
