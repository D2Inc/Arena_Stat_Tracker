"""Unusual draws: clumps, floods, screws, color screw and long streaks vs. a fair shuffle.

Every check counts the games where something odd happened and compares that with the
number a fair shuffle would give for the same decks, hands and draw counts. The fair
chance of each event is estimated per game by Monte Carlo (shuffling the real library
many times), then the games are combined with a Poisson-binomial test.

Two families, so that my mulligan choices can't bias the result:

* **Opening hands.** Every 7-card hand Arena dealt (mulligans included), simulated with
  Arena's Bo1 hand smoother (draw two hands, keep the one whose land count is closer
  to the deck's average) in best-of-one games.
* **Hand plus first 3 draws.** Given the hand I actually kept, are the first 3 fair draws
  odd? The kept hand is fixed and only the library is shuffled, so a hand that was
  already odd adds nothing either way.

Draw streaks use every fair draw of the game (the draws before the first scry, surveil
or similar), again given the kept hand.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from . import stats
from .collect import GameRecord

WUBRG = "WUBRG"
SIMS = 4000
WINDOW_DRAWS = 3
LAND_RUN = 4        # lands in a row among draws
SPELL_RUN = 7       # spells in a row among draws

# info(grp) -> (is_land, colors needed to cast (set), colors a land can make (set or None = any))
CardInfo = Callable[[int], tuple[bool, frozenset, Optional[frozenset]]]


@dataclass
class Odd:
    key: str
    title: str
    detail: str
    n: int = 0
    observed: float = 0.0
    expected: float = 0.0
    p: float = 1.0
    sd: float = 0.0
    examples: list = field(default_factory=list)

    @property
    def ratio(self) -> Optional[float]:
        return self.observed / self.expected if self.expected > 0 else None

    def verdict(self) -> str:
        if self.expected < 1 and self.observed < 2:
            return "too rare to judge yet"
        if self.p < 0.01:
            return "more than chance" if self.observed > self.expected else "less than chance"
        if self.p < 0.05:
            return "borderline (likely chance after many tests)"
        return "consistent with a fair shuffle"


# ---------------------------------------------------------------- card info helpers

_ADD = re.compile(r"Add ([^.|]*)")
_SYM = re.compile(r"\{o?([WUBRGC])\}")


def land_colors(name: str, text: str) -> Optional[frozenset]:
    """Colors a land can make, from its rules text. None = any color / fetch / unknown."""
    basics = {"Plains": "W", "Island": "U", "Swamp": "B", "Mountain": "R", "Forest": "G"}
    if name in basics:
        return frozenset(basics[name])
    if "any color" in text or "basic land" in text:
        return None
    out = set()
    for m in _ADD.finditer(text):
        out |= {s for s in _SYM.findall(m.group(1)) if s in WUBRG}
    if not out and "Add" not in text:
        return None
    return frozenset(out)


def cost_colors(cost: str) -> frozenset:
    """Colors in an Arena cost like ``o2oGoW`` (hybrid counts as either: ignored)."""
    return frozenset(c for c in re.findall(r"o([WUBRG])(?![/)])", cost or ""))


# ---------------------------------------------------------------- events

def _clump(cards: list[int], spells: set[int], k: int) -> bool:
    c = Counter(x for x in cards if x in spells)
    return any(v >= k for v in c.values())


def _longest(seq: list[bool], value: bool) -> int:
    best = run = 0
    for x in seq:
        run = run + 1 if x == value else 0
        best = max(best, run)
    return best


def _color_screw(cards: list[int], info: CardInfo) -> bool:
    lands = [info(c) for c in cards if info(c)[0]]
    if len(lands) < 3:
        return False
    if any(l[2] is None for l in lands):
        return False
    have = frozenset().union(*(l[2] for l in lands))
    need = frozenset().union(*(info(c)[1] for c in cards if not info(c)[0])) if cards else frozenset()
    return bool(need - have)


# ---------------------------------------------------------------- simulation

def _deal(deck: list[int], is_land: Callable[[int], bool], smooth: bool, rng: random.Random) -> list[int]:
    lib = deck[:]
    rng.shuffle(lib)
    a = lib[:7]
    if not smooth:
        return a
    b = lib[7:14] if len(lib) >= 14 else a
    target = 7 * sum(is_land(c) for c in deck) / len(deck)
    da = abs(sum(is_land(c) for c in a) - target)
    db = abs(sum(is_land(c) for c in b) - target)
    if db < da or (db == da and rng.random() < 0.5):
        return b
    return a


def _fair_prefix(r: GameRecord) -> list:
    out = []
    for d in r.draws:
        if not d.fair:
            break
        out.append(d)
    return out


def _library(r: GameRecord) -> Optional[list[int]]:
    kept = r.hands[-1].cards if r.hands else None
    if not kept or len(kept) != 7:
        return None
    lib = Counter(r.deck)
    lib.subtract(Counter(kept))
    if any(v < 0 for v in lib.values()):
        return None
    lib.subtract(Counter(r.bottomed))   # bottomed cards sit under the rest: never drawn early
    if any(v < 0 for v in lib.values()):
        return None
    return list(lib.elements())


def analyze(recs: Iterable[GameRecord], info: CardInfo, sims: int = SIMS, seed: int = 7) -> list[Odd]:
    rng = random.Random(seed)
    recs = [r for r in recs if r.deck and r.hands]
    land = lambda g: info(g)[0]

    defs = [
        Odd("hand_triple", "Three of the same card in an opening hand",
            "any non-land card 3 or 4 times in a 7-card hand Arena dealt"),
        Odd("w_triple", "Three of the same card in hand + first 3 draws",
            "a non-land card reaching 3+ copies in the first 10 cards, given the kept hand"),
        Odd("w_four", "All four copies in hand + first 3 draws",
            "a non-land card reaching 4 copies in the first 10 cards, given the kept hand"),
        Odd("w_flood", "Flood: 7+ lands in hand + first 3 draws",
            "7 or more lands among the first 10 cards, given the kept hand"),
        Odd("w_screw", "Screw: 2 or fewer lands in hand + first 3 draws",
            "2 or fewer lands among the first 10 cards, given the kept hand"),
        Odd("w_color", "Color screw in hand + first 3 draws",
            "3+ lands, but a color my spells there need is missing (two-color+ decks only)"),
        Odd("land_run", f"{LAND_RUN}+ lands in a row",
            f"{LAND_RUN} or more land draws back to back among fair draws"),
        Odd("spell_run", f"{SPELL_RUN}+ spells in a row",
            f"{SPELL_RUN} or more non-land draws back to back among fair draws"),
    ]
    by = {o.key: o for o in defs}
    obs: dict[str, list[int]] = {k: [] for k in by}
    prob: dict[str, list[float]] = {k: [] for k in by}

    def add(key: str, observed: bool, p: float, r: GameRecord) -> None:
        obs[key].append(int(observed))
        prob[key].append(p)
        if observed:
            by[key].examples.append(r.match_id)

    for r in recs:
        spells = {g for g, n in Counter(r.deck).items() if not land(g) and n >= 3}
        smooth = r.best_of == 1
        multi = len(frozenset().union(*(info(g)[1] for g in r.deck if not land(g)))) >= 2

        # Opening hands, every one Arena dealt.
        hp = sum(_clump(_deal(r.deck, land, smooth, rng), spells, 3) for _ in range(sims)) / sims
        for h in r.hands:
            if len(h.cards) == 7:
                add("hand_triple", _clump(h.cards, spells, 3), hp, r)

        lib = _library(r)
        if lib is None:
            continue
        kept = [c for c in r.hands[-1].cards]
        for b in r.bottomed:
            if b in kept:
                kept.remove(b)
        fair = _fair_prefix(r)

        if len(fair) >= WINDOW_DRAWS:
            seen = kept + [d.grp_id for d in fair[:WINDOW_DRAWS]]
            nl = len(seen)
            ev = {"w_triple": lambda s: _clump(s, spells, 3), "w_four": lambda s: _clump(s, spells, 4),
                  "w_flood": lambda s: sum(map(land, s)) >= 7, "w_screw": lambda s: sum(map(land, s)) <= 2}
            if multi:
                ev["w_color"] = lambda s: _color_screw(s, info)
            hits = Counter()
            for _ in range(sims):
                sample = kept + rng.sample(lib, WINDOW_DRAWS)
                for k, f in ev.items():
                    hits[k] += f(sample)
            for k, f in ev.items():
                add(k, f(seen), hits[k] / sims, r)
            assert nl == len(kept) + WINDOW_DRAWS

        k = len(fair)
        if k >= LAND_RUN:
            seq = [land(d.grp_id) for d in fair]
            lr = sr = 0
            for _ in range(sims):
                s = [land(c) for c in rng.sample(lib, k)]
                lr += _longest(s, True) >= LAND_RUN
                sr += _longest(s, False) >= SPELL_RUN
            add("land_run", _longest(seq, True) >= LAND_RUN, lr / sims, r)
            add("spell_run", _longest(seq, False) >= SPELL_RUN, sr / sims, r)

    for o in defs:
        t = stats.poisson_binomial_test(obs[o.key], prob[o.key])
        o.n, o.observed, o.expected, o.p, o.sd = t["n"], t["observed"], t["expected"], t["p"], t["sd"]
    return defs

