"""Shuffle checks split by the deck I played and the deck I faced.

Deck labels come from the deck-accuracy history (``mtgbot-accuracy`` / ``mtgbot-decks``):
my deck is Arena's name for the deck I picked, the opponent's deck is the guesser's call made
afterwards from every card they showed in the saved log (the live guesser doesn't need to run).
Games with no label are grouped as "No deck label yet".

A fair shuffle doesn't care about decks, so each group should look fair on its own, and the
groups shouldn't differ from each other. The "groups differ?" test adds up each group's
squared z-score (chi-square with one degree of freedom per group).
"""

from __future__ import annotations

import math
import random
import re
import time
from collections import Counter, defaultdict
from typing import Optional

from . import stats
from .analyze import _draw_land_sums, checks_for, tally
from .collect import GameRecord

NO_LABEL = "No deck label yet"
MIN_GAMES = 5        # groups smaller than this are pooled into "Other (fewer than 5 games)"
SMALL = "Other (fewer than 5 games)"


def load_labels(path: Optional[str] = None) -> dict[str, tuple[str, str]]:
    """{match_id: (my deck, opponent deck)} from the accuracy history; {} if there is none."""
    try:
        from ..accuracy.collect import load_games
        from ..accuracy.decks import UNCLEAR, my_deck, opponent_deck
    except Exception:
        return {}
    try:
        games = load_games(path)
    except Exception:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for g in sorted(games, key=lambda g: g.game_number):
        mine, opp = my_deck(g), opponent_deck(g)
        prev = out.get(g.match_id)
        # a later game's settled call wins over an earlier unclear one
        if prev is None or (prev[1] == UNCLEAR and opp != UNCLEAR):
            out[g.match_id] = (mine, opp)
    return out


def _row(label: str, recs: list[GameRecord]) -> dict:
    o, e, v, n = _draw_land_sums(recs)
    z = (o - e) / math.sqrt(v) if v > 0 else 0.0
    opener = next((c for c in checks_for(recs) if c.key == "opener_lands"), None)
    t = tally(recs)
    done = [r for r in recs if r.result in ("win", "loss")]
    wins = sum(r.result == "win" for r in done)
    return {
        "group": label, "games": len(recs), "wins": wins, "winrate": wins / len(done) if done else None,
        "draws": n, "lands_drawn": o, "lands_expected": e, "z": z, "p": stats.chi2_sf(z * z, 1) if v > 0 else 1.0,
        "opener_hands": opener.n if opener else 0,
        "opener_lands": opener.observed if opener else 0.0,
        "opener_expected": opener.expected if opener else 0.0,
        "opener_z": opener.z if opener else 0.0,
        **{k: {"count": t[k]["count"], "expected": t[k]["expected"], "judged": t[k]["judged"]}
           for k in ("flood", "screw", "odd")},
    }


def _split(recs: list[GameRecord], key) -> dict:
    groups: dict[str, list[GameRecord]] = defaultdict(list)
    for r in recs:
        groups[key(r)].append(r)
    small = [r for name, rs in groups.items() if len(rs) < MIN_GAMES for r in rs]
    big = {name: rs for name, rs in groups.items() if len(rs) >= MIN_GAMES}
    rows = [_row(name, rs) for name, rs in sorted(big.items(), key=lambda x: -len(x[1]))]
    if small:
        rows.append(_row(SMALL, small))
    # do the groups differ more than chance? (draws, then opening hands)
    judged = [r for r in rows if r["draws"] >= 20]
    chi = sum(r["z"] ** 2 for r in judged)
    hands = [r for r in rows if r["opener_hands"] >= 20]
    chi_h = sum(r["opener_z"] ** 2 for r in hands)
    return {"rows": rows,
            "differ_draws": {"groups": len(judged), "chi2": chi,
                             "p": stats.chi2_sf(chi, len(judged)) if judged else 1.0},
            "differ_hands": {"groups": len(hands), "chi2": chi_h,
                             "p": stats.chi2_sf(chi_h, len(hands)) if hands else 1.0}}


def binom_two_sided(k: int, n: int, q: float = 0.5) -> float:
    """Exact two-sided binomial p-value (sum of outcomes no more likely than k)."""
    if n == 0:
        return 1.0
    pmf = [math.comb(n, i) * q ** i * (1 - q) ** (n - i) for i in range(n + 1)]
    return min(1.0, sum(x for x in pmf if x <= pmf[k] * (1 + 1e-9)))


def play_first(recs: list[GameRecord], key) -> list[dict]:
    """How often I went first in game 1 of a match, per group (Arena flips a coin: 50%)."""
    groups: dict[str, list[bool]] = defaultdict(list)
    for r in recs:
        if r.game_number == 1 and r.on_play is not None:
            groups[key(r)].append(bool(r.on_play))
    pooled: dict[str, list[bool]] = defaultdict(list)
    for name, xs in groups.items():
        pooled[name if len(xs) >= MIN_GAMES else SMALL] += xs
    rows = []
    for name, xs in sorted(pooled.items(), key=lambda x: (x[0] == SMALL, -len(x[1]))):
        k, n = sum(xs), len(xs)
        rows.append({"group": name, "matches": n, "first": k, "rate": k / n, "p": binom_two_sided(k, n)})
    return rows


def opponents_by_deck(recs: list[GameRecord], mine, opp, reps: int = 2000, seed: int = 3) -> dict:
    """Does the deck I pick change which decks I face? Compares the opponent mix between my
    decks (one row per match, unclear opponents left out). Permutation test on the
    chi-square statistic, since the counts are small."""
    from ..accuracy.decks import UNCLEAR
    pairs = []
    for r in recs:
        if r.game_number == 1 and opp(r) not in (UNCLEAR, NO_LABEL) and mine(r) != NO_LABEL:
            pairs.append((mine(r), opp(r)))
    mine_n = Counter(m for m, _ in pairs)
    pairs = [(m if mine_n[m] >= MIN_GAMES else SMALL, o) for m, o in pairs]
    opp_n = Counter(o for _, o in pairs)
    pairs = [(m, o if opp_n[o] >= 3 else "Other decks") for m, o in pairs]
    rows_m = sorted({m for m, _ in pairs})
    cols = sorted({o for _, o in pairs})

    def chi(ps):
        t = Counter(ps)
        rm, co, n = Counter(m for m, _ in ps), Counter(o for _, o in ps), len(ps)
        return sum((t[(m, o)] - rm[m] * co[o] / n) ** 2 / (rm[m] * co[o] / n)
                   for m in rows_m for o in cols if rm[m] and co[o])

    table = {m: {o: sum(1 for x in pairs if x == (m, o)) for o in cols} for m in rows_m}
    if len(rows_m) < 2 or len(cols) < 2:
        return {"matches": len(pairs), "table": table, "p": None}
    obs = chi(pairs)
    rng = random.Random(seed)
    ms, os_ = [m for m, _ in pairs], [o for _, o in pairs]
    hits = 0
    for _ in range(reps):
        rng.shuffle(os_)
        hits += chi(list(zip(ms, os_))) >= obs - 1e-9
    return {"matches": len(pairs), "table": table, "p": (hits + 1) / (reps + 1)}


COLOR_NAMES = {"W": "White", "U": "Blue", "B": "Black", "R": "Red", "G": "Green"}
NO_RANK = "Unranked or rank not recorded"
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def deck_colors(deck: list[int], card_of, min_share: float = 0.12) -> str:
    """'Mono-Green', 'WG', 'Colorless': the colours in the mana costs of the deck's nonland
    cards. A colour needs 12%+ of the nonland copies, so a few adventure or two-faced cards
    with an off-colour face don't add it. '' if a card is unknown."""
    counts = {ch: 0 for ch in COLOR_NAMES}
    spells = 0
    for g in deck:
        c = card_of(g) if card_of else None
        if c is None:
            return ""
        if "Land" in (c.types or []):
            continue
        spells += 1
        cols = set()
        for sym in re.findall(r"\{([^}]*)\}", c.mana_cost or ""):
            cols |= {ch for ch in sym.upper() if ch in COLOR_NAMES}
        for ch in cols:
            counts[ch] += 1
    found = [ch for ch in "WUBRG" if spells and counts[ch] / spells >= min_share]
    if not found:
        return "Colorless"
    if len(found) == 1:
        return "Mono-" + COLOR_NAMES[found[0]]
    return "".join(found)


def rank_tier(r: GameRecord) -> str:
    rank = getattr(r, "rank", "") or ""
    return rank.split(" ")[0] if rank else NO_RANK


def _day(r: GameRecord) -> str:
    if not r.started_ms:
        return "Unknown day"
    return time.strftime("%Y-%m-%d", time.localtime(r.started_ms / 1000))


def _weekday(r: GameRecord) -> str:
    if not r.started_ms:
        return "Unknown day"
    return WEEKDAYS[time.localtime(r.started_ms / 1000).tm_wday]


def more_splits(recs: list[GameRecord], card_of=None) -> dict:
    """Draw checks by rank tier, by day, by weekday and by the colours of the deck played."""
    out = {"rank": _split(recs, rank_tier), "day": _split(recs, _day), "weekday": _split(recs, _weekday)}
    if card_of:
        out["colors"] = _split(recs, lambda r: deck_colors(r.deck, card_of) or "Unknown colours")
    return out


def by_deck(recs: list[GameRecord], labels: dict[str, tuple[str, str]], card_of=None) -> dict:
    def mine(r):
        return labels.get(r.match_id, (NO_LABEL, NO_LABEL))[0]

    def opp(r):
        return labels.get(r.match_id, (NO_LABEL, NO_LABEL))[1]

    labelled = sum(r.match_id in labels for r in recs)
    return {"labelled_games": labelled, "games": len(recs),
            "mine": _split(recs, mine), "opponent": _split(recs, opp),
            "play_first": play_first(recs, mine), "matchups": opponents_by_deck(recs, mine, opp),
            "more": more_splits(recs, card_of)}


def _fmt_p(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.2f}"


def _flag(d: dict) -> str:
    return f"{d['count']} ({d['expected']:.1f})" if d["judged"] else "-"


def _split_table(part: dict, title: str) -> list[str]:
    L: list[str] = []
    L += [f"### {title}", "",
          f"| {title} | Games | Won | Draws checked | Lands drawn (fair) | p | Opening-hand lands (fair) "
          "| Flooded | Stuck on lands | Odd draws |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in part["rows"]:
        wr = f"{r['wins']} ({r['winrate']:.0%})" if r["winrate"] is not None else "-"
        L.append(f"| {r['group']} | {r['games']} | {wr} | {r['draws']} | "
                 f"{r['lands_drawn']:.0f} ({r['lands_expected']:.1f}) | {_fmt_p(r['p'])} | "
                 f"{r['opener_lands']:.0f} ({r['opener_expected']:.1f}) | {_flag(r['flood'])} | "
                 f"{_flag(r['screw'])} | {_flag(r['odd'])} |")
    d, h = part["differ_draws"], part["differ_hands"]
    L += ["", f"Do the groups differ more than chance? Draws: p {_fmt_p(d['p'])} over {d['groups']} "
              f"group(s) with 20+ draws. Opening hands: p {_fmt_p(h['p'])} over {h['groups']} group(s) "
              "with 20+ hands. Under 0.05 would be worth a closer look; with small groups only big "
              "differences can show up.", ""]
    return L


def render(res: dict) -> list[str]:
    L = ["## By deck", ""]
    if not res["labelled_games"]:
        L += ["No deck labels yet. Run `mtgbot-accuracy` once to label your deck and the opponent's "
              "deck for every saved game, then run this again.", ""]
        return L
    L += [f"{res['labelled_games']} of {res['games']} games have deck labels. Your deck is Arena's name "
          "for it; the opponent's deck is the guesser's call from every card they showed (worked out "
          "afterwards from the saved log). A fair shuffle ignores decks, so every row should look "
          "fair and the rows shouldn't differ. Groups under 5 games are pooled. Numbers in brackets "
          "are what a fair shuffle gives on average.", ""]
    for part, title in ((res["mine"], "Deck I played"), (res["opponent"], "Deck I faced")):
        L += _split_table(part, title)

    L += ["### Going first, by the deck I played", "",
          "Game 1 of each match only (Arena flips a coin, so 50% is fair; later games of a best-of-three "
          "go to the loser's choice).", "",
          "| Deck I played | Matches | Went first | p (vs 50%) |", "|---|---|---|---|"]
    for r in res["play_first"]:
        L.append(f"| {r['group']} | {r['matches']} | {r['first']} ({r['rate']:.0%}) | {_fmt_p(r['p'])} |")
    m = res["matchups"]
    L += ["", "### Opponents I got, by the deck I played", "",
          "Matches where the opponent's deck was clear. If matchmaking ignores my deck, each of my decks "
          "should meet roughly the same mix. Opponent decks seen fewer than 3 times are pooled.", ""]
    if m["table"]:
        cols = sorted({o for row in m["table"].values() for o in row})
        L += ["| Deck I played | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
        for me, row in m["table"].items():
            L.append(f"| {me} | " + " | ".join(str(row.get(o, 0)) for o in cols) + " |")
        L.append("")
    if m["p"] is None:
        L += ["Not enough different decks yet to compare.", ""]
    else:
        L += [f"Does my deck change the opponent mix? p {_fmt_p(m['p'])} over {m['matches']} matches "
              "(permutation test). Under 0.05 would be worth a closer look.", ""]
    return L


def render_more(more: dict, note: str = "") -> list[str]:
    """Draw checks by deck colours, rank tier, weekday and date."""
    L = ["## By colours, rank and day", "",
         "The same checks for every game, split other ways. A fair shuffle doesn't know your colours, "
         "rank or the date, so every row should look fair and the rows shouldn't differ. Rank is the "
         "constructed rank Arena reported before the game (ranked games only; games saved before "
         "rank tracking have none). Days are in this computer's time zone. Groups under 5 games are "
         "pooled." + note, ""]
    for key, title in (("colors", "Colours of my deck"), ("rank", "My rank going in"),
                       ("weekday", "Day of the week"), ("day", "Date")):
        if key in more:
            L += _split_table(more[key], title)
    return L
