"""Rank likely opponent archetypes from the cards they've shown.

A simple Bayes model:

* prior = the archetype's share of the meta, with a slice kept back for "something else"
  (off-meta or brewed decks);
* each card the opponent has shown multiplies an archetype's score by how often that card
  appears in its sample lists. Cards the lists don't have get a floor rather than zero, since
  players swap flex slots and mana bases (a higher floor for lands), and showing more copies
  than any list plays costs extra;
* "something else" scores each card by how common it is across the whole meta, and gives cards
  no listed deck plays a fairly high score. So a known deck with a few swapped cards still beats
  "something else", but a pile of cards no archetype plays doesn't.

Cards seen in every game of a match count (same deck, maybe sideboarded), and from game 2 on
sideboard cards count too.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .meta import BASIC_LANDS, Archetype, Meta, norm

OTHER = "Something else (off-meta)"


@dataclass
class CardStats:
    name: str
    incl_main: float = 0.0     # fraction of lists with it in the main deck
    incl_any: float = 0.0      # ... in main or sideboard
    avg_main: float = 0.0      # average main-deck copies (over all lists)
    avg_side: float = 0.0
    max_main: int = 0
    max_any: int = 0


def _stats(a: Archetype) -> dict[str, CardStats]:
    n = len(a.decks) or 1
    out: dict[str, CardStats] = {}
    for d in a.decks:
        keys_main = {}
        for name, c in d.main.items():
            keys_main[norm(name)] = (name, keys_main.get(norm(name), (name, 0))[1] + c)
        keys_side = {}
        for name, c in d.side.items():
            keys_side[norm(name)] = (name, keys_side.get(norm(name), (name, 0))[1] + c)
        for k in set(keys_main) | set(keys_side):
            disp = (keys_main.get(k) or keys_side.get(k))[0]
            s = out.setdefault(k, CardStats(disp))
            m = keys_main.get(k, ("", 0))[1]
            sd = keys_side.get(k, ("", 0))[1]
            if m:
                s.incl_main += 1 / n
            s.incl_any += 1 / n
            s.avg_main += m / n
            s.avg_side += sd / n
            s.max_main = max(s.max_main, m)
            s.max_any = max(s.max_any, m + sd)
    return out


@dataclass
class Ranked:
    name: str
    probability: float
    meta_share: float
    matched: list[str] = field(default_factory=list)      # seen cards this archetype plays
    unmatched: list[str] = field(default_factory=list)    # seen cards it doesn't
    colors: str = ""
    url: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "probability": round(self.probability, 4),
                "meta_share": round(self.meta_share, 4), "colors": self.colors,
                "matched": self.matched, "unmatched": self.unmatched, "url": self.url}


@dataclass
class Guess:
    ranking: list[Ranked]
    other: float
    likely_unseen: list[dict]
    seen: list[dict]
    game_number: int = 1
    meta_source: str = ""
    meta_age_days: Optional[float] = None
    no_meta: bool = False

    @property
    def top(self) -> Optional[Ranked]:
        return self.ranking[0] if self.ranking else None

    def to_dict(self) -> dict:
        return {
            "archetypes": [r.to_dict() for r in self.ranking],
            "other_probability": round(self.other, 4),
            "likely_unseen": self.likely_unseen,
            "cards_used": len(self.seen),
            "game_number": self.game_number,
            "meta_source": self.meta_source,
            "meta_age_days": None if self.meta_age_days is None else round(self.meta_age_days, 1),
            **({"no_meta": True} if self.no_meta else {}),
        }

    def summary_line(self, n: int = 3) -> str:
        if self.no_meta:
            return "Opponent deck: no meta data yet (run: mtgbot-deck update)"
        if not self.seen:
            return "Opponent deck: no cards seen yet"
        parts = [f"{r.name} {r.probability:.0%}" for r in self.ranking[:n] if r.probability >= 0.01]
        if self.other >= 0.05:
            parts.append(f"off-meta {self.other:.0%}")
        return "Opponent deck: " + (", ".join(parts) or "unclear")

    def text(self, n: int = 5, unseen: int = 8) -> str:
        lines = [self.summary_line(n)]
        if self.no_meta or not self.seen:
            return lines[0]
        for r in self.ranking[:n]:
            if r.probability < 0.01:
                break
            extra = f"; doesn't play: {', '.join(r.unmatched)}" if r.unmatched else ""
            lines.append(f"    {r.probability:5.0%}  {r.name} ({r.colors or '?'}, {r.meta_share:.1%} of meta)"
                         f"  matches {len(r.matched)}/{len(self.seen)}{extra}")
        if self.likely_unseen:
            lines.append("  Watch for: " + ", ".join(
                f"{c['name']} (~{c['expected_copies']:.1f})" for c in self.likely_unseen[:unseen]))
        return "\n".join(lines)


def match_seen(match: Any, cards: Any = None) -> list[dict]:
    """Cards the opponent showed across every game of a match: name, copies (most in one game)."""
    best: dict[str, dict] = {}
    for g in getattr(match, "games", []):
        for sc in g.opponent_seen.values():
            name = sc.name or (cards.name(sc.grp_id) if cards else f"#{sc.grp_id}")
            k = norm(name)
            cur = best.get(k)
            if cur is None:
                best[k] = {"name": name, "copies": sc.copies, "first_turn": sc.first_turn,
                           "game": g.game_number}
            else:
                cur["copies"] = max(cur["copies"], sc.copies)
    return list(best.values())


class Guesser:
    def __init__(self, meta: Meta, cards: Any = None, other_prior: float = 0.08,
                 floor: float = 0.06, land_floor: float = 0.25, basic_floor: float = 0.15,
                 other_known: float = 0.1, other_unknown: float = 0.25,
                 extra_copy_penalty: float = 0.25) -> None:
        self.meta = meta
        self.cards = cards
        self.other_prior = other_prior
        self.floor = floor                   # nonland card the archetype's lists don't play
        self.land_floor = land_floor         # nonbasic land they don't play
        self.basic_floor = basic_floor       # basic land they don't play
        self.other_known = other_known       # "something else": floor for cards the meta plays
        self.other_unknown = other_unknown   # "something else": card no listed deck plays
        self.extra_copy_penalty = extra_copy_penalty
        self.archetypes = [a for a in meta.archetypes if a.decks]
        self._stats = [_stats(a) for a in self.archetypes]
        total = sum(max(a.meta_share, 1e-4) for a in self.archetypes) or 1.0
        self._prior = [max(a.meta_share, 1e-4) / total * (1 - other_prior) for a in self.archetypes]
        # how common each card is across the meta (share-weighted, main or sideboard)
        self._popularity: dict[str, float] = {}
        for a, st in zip(self.archetypes, self._stats):
            w = max(a.meta_share, 1e-4) / total
            for k, cs in st.items():
                self._popularity[k] = self._popularity.get(k, 0.0) + w * cs.incl_any
        self._land_cache: dict[str, Optional[bool]] = {}

    # ----- helpers -----
    def _is_land(self, key: str, display: str) -> bool:
        if key in BASIC_LANDS:
            return True
        if key not in self._land_cache:
            land = None
            finder = getattr(self.cards, "find_by_name", None)
            if finder:
                c = finder(display)
                land = c.is_land if c else None
            self._land_cache[key] = land
        return bool(self._land_cache[key])

    def _other_p(self, key: str) -> float:
        pop = self._popularity.get(key)
        if pop is None:
            return self.other_unknown
        return self.other_known + (1 - self.other_known) * pop

    def _card_p(self, s: Optional[CardStats], key: str, disp: str, copies: int, sideboards: bool) -> float:
        if key in BASIC_LANDS:
            floor = self.basic_floor
        elif self._is_land(key, disp):
            floor = self.land_floor
        else:
            floor = self.floor
        if s is None:
            return floor
        incl = max(s.incl_main, 0.8 * s.incl_any) if sideboards else s.incl_main
        if incl <= 0:
            return floor
        p = floor + (1 - floor) * incl
        cap = s.max_any if sideboards else s.max_main
        if cap and copies > cap:
            p *= self.extra_copy_penalty ** (copies - cap)
        return p

    # ----- main -----
    def guess(self, seen: Iterable[dict], game_number: int = 1, unseen: int = 10) -> Guess:
        seen = [s for s in seen if s.get("name")]
        if not self.archetypes:
            return Guess([], 1.0, [], seen, game_number, self.meta.source, self.meta.age_days, no_meta=True)
        sideboards = game_number > 1
        keyed = [(norm(s["name"]), s["name"], int(s.get("copies", 1) or 1)) for s in seen]
        logs = []
        details = []
        for prior, st in zip(self._prior, self._stats):
            lp = math.log(prior)
            matched, unmatched = [], []
            for key, disp, copies in keyed:
                p = self._card_p(st.get(key), key, disp, copies, sideboards)
                lp += math.log(p)
                (matched if st.get(key) and (st[key].incl_main > 0 or sideboards) else unmatched).append(disp)
            logs.append(lp)
            details.append((matched, unmatched))
        other_lp = math.log(self.other_prior) + sum(math.log(self._other_p(k)) for k, _, _ in keyed)
        top = max(logs + [other_lp])
        weights = [math.exp(x - top) for x in logs]
        other_w = math.exp(other_lp - top)
        z = sum(weights) + other_w
        ranking = [Ranked(a.name, w / z, a.meta_share, m, u, a.colors, a.url)
                   for a, w, (m, u) in zip(self.archetypes, weights, details)]
        order = sorted(range(len(ranking)), key=lambda i: -ranking[i].probability)
        ranking = [ranking[i] for i in order]
        likely = self._likely_unseen([(self._stats[i], ranking_i.probability, ranking_i.name)
                                      for i, ranking_i in zip(order, ranking)],
                                     {k: c for k, _, c in keyed}, sideboards, unseen)
        return Guess(ranking, other_w / z, likely, seen, game_number, self.meta.source, self.meta.age_days)

    def _likely_unseen(self, ranked: list[tuple[dict[str, CardStats], float, str]],
                       seen_copies: dict[str, int], sideboards: bool, limit: int) -> list[dict]:
        considered = [(st, p, name) for st, p, name in ranked if p >= 0.05][:4]
        if not considered:
            return []
        mass = sum(p for _, p, _ in considered)
        score: dict[str, float] = {}
        names: dict[str, str] = {}
        where: dict[str, list[str]] = {}
        for st, p, aname in considered:
            w = p / mass
            for key, s in st.items():
                copies = s.avg_main + (0.5 * s.avg_side if sideboards else 0.0)
                left = max(0.0, copies - seen_copies.get(key, 0))
                if left < 0.05:
                    continue
                score[key] = score.get(key, 0.0) + w * left
                names.setdefault(key, s.name)
                if s.incl_main >= 0.5:
                    where.setdefault(key, []).append(aname)
        rows = [(k, v) for k, v in score.items() if not self._is_land(k, names[k])]
        rows.sort(key=lambda kv: -kv[1])
        return [{"name": names[k], "expected_copies": round(v, 2), "archetypes": where.get(k, [])}
                for k, v in rows[:limit] if v >= 0.25]
