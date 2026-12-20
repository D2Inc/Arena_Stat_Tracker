"""Deck, deck-version, rank and matchup tables from the game database.

Everything is counted per match (Bo3 matches count once); play/draw is game 1's. A deck
version is the exact main deck of game 1, so sideboarded games don't make new versions.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections import Counter, OrderedDict
from typing import Callable, Optional

from .history import _clip, match_rows

RANKS = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Mythic"]
UNCLEAR = "Unclear (too few cards seen)"


def rank_value(rank: str) -> Optional[float]:
    """'Gold 3' -> comparable number (higher = better)."""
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


def _wl(rows) -> dict:
    w = sum(r["result"] == "win" for r in rows)
    l = sum(r["result"] == "loss" for r in rows)
    return {"wins": w, "losses": l, "matches": w + l, "winrate": (w / (w + l)) if w + l else None}


# Arena's default names: "Imported Deck (13)" and "Imported Deck (11)" are different decks.
_DEFAULT_NAMES = {"imported deck", "new deck", "deck"}


def deck_family(name: str) -> str:
    """Arena names a copied deck "Name (2)", "Name (3)" ...; count those with the original.
    The lists still differ, so each copy shows up as its own version of the deck."""
    m = re.match(r"^(.*\S)\s+\(\d+\)$", name or "")
    if not m or m.group(1).strip().lower() in _DEFAULT_NAMES:
        return name
    return m.group(1)


def _deck_label(r: dict) -> str:
    if r["deck_name"]:
        return deck_family(r["deck_name"])
    return f"Unnamed {r['my_archetype']}" if r["my_archetype"] else "Unnamed deck"


def _day(ms: Optional[int]) -> Optional[dt.date]:
    return dt.datetime.fromtimestamp(ms / 1000).date() if ms else None


def _g1_hashes(conn: sqlite3.Connection) -> dict[str, str]:
    return {m: h for m, h in conn.execute(
        "SELECT match_id, deck_hash FROM games WHERE game_number = 1 AND deck_hash != ''")}


def _version_cards(conn: sqlite3.Connection, dh: str,
                   name_of: Optional[Callable[[int], str]] = None) -> Counter:
    """Card name -> copies for one deck version (Arena names from the deck history, else ids)."""
    row = conn.execute("""SELECT g.accuracy_json FROM games g
                          WHERE g.deck_hash = ? AND g.accuracy_json IS NOT NULL LIMIT 1""", (dh,)).fetchone()
    if row:
        cards = (json.loads(row[0]) or {}).get("my_deck_cards") or {}
        if cards:
            return Counter(cards)
    d = conn.execute("SELECT cards_json FROM decks WHERE deck_hash = ?", (dh,)).fetchone()
    out: Counter = Counter()
    for grp, n in (json.loads(d[0]) if d and d[0] else {}).items():
        nm = name_of(int(grp)) if name_of else ""
        out[nm or f"#{grp}"] += n
    return out


def _diff(old: Counter, new: Counter) -> str:
    plus = new - old
    minus = old - new
    parts = [f"+{n} {c}" for c, n in sorted(plus.items())] + [f"-{n} {c}" for c, n in sorted(minus.items())]
    return ", ".join(parts)


def deck_stats(conn: sqlite3.Connection, ranked_only: bool = False,
               name_of: Optional[Callable[[int], str]] = None) -> list[dict]:
    """One entry per deck name: record, play/draw, last played, and its versions in order."""
    rows = [r for r in match_rows(conn, ranked_only=ranked_only) if r["result"] in ("win", "loss")]
    rows.sort(key=lambda r: r["started_ms"] or 0)
    g1 = _g1_hashes(conn)
    decks: "OrderedDict[str, list[dict]]" = OrderedDict()
    for r in rows:
        decks.setdefault(_deck_label(r), []).append(r)
    out = []
    for name, rs in decks.items():
        versions: "OrderedDict[str, list[dict]]" = OrderedDict()
        for r in rs:
            versions.setdefault(g1.get(r["match_id"]) or r["deck_hash"] or "?", []).append(r)
        vlist, prev = [], None
        for i, (dh, vr) in enumerate(versions.items(), 1):
            cards = _version_cards(conn, dh, name_of) if dh != "?" else Counter()
            vlist.append({"version": i, "deck_hash": dh, **_wl(vr),
                          "first": _day(vr[0]["started_ms"]), "last": _day(vr[-1]["started_ms"]),
                          "changes": _diff(prev, cards) if prev is not None and cards else ""})
            prev = cards or prev
        out.append({"deck": name, **_wl(rs),
                    "on_play": _wl([r for r in rs if r["on_play_g1"] == 1]),
                    "on_draw": _wl([r for r in rs if r["on_play_g1"] == 0]),
                    "last": _day(rs[-1]["started_ms"]), "versions": vlist})
    out.sort(key=lambda d: (-(d["matches"]), d["deck"]))
    return out


def rank_history(conn: sqlite3.Connection) -> dict:
    """Rank by day (ranked matches): start and end rank, record, and the peak."""
    rows = [r for r in match_rows(conn, ranked_only=True) if r["rank"]]
    rows.sort(key=lambda r: r["started_ms"] or 0)
    days: "OrderedDict[dt.date, list[dict]]" = OrderedDict()
    for r in rows:
        days.setdefault(_day(r["started_ms"]), []).append(r)
    out_days = []
    for i, (d, rs) in enumerate(days.items()):
        # A day ends at the rank the next day starts at, when we know it. Ranks reset at the start of
        # each month's season, so only a next day in the same month counts.
        keys = list(days)
        nxt = (days[keys[i + 1]][0]["rank"]
               if i + 1 < len(keys) and (keys[i + 1].year, keys[i + 1].month) == (d.year, d.month) else None)
        out_days.append({"day": d, "start": rs[0]["rank"], "end": nxt or rs[-1]["rank"],
                         "end_known": nxt is not None, **_wl(rs)})
    peak = max(rows, key=lambda r: (rank_value(r["rank"]) or -1), default=None)
    return {"days": out_days, "peak": peak["rank"] if peak else "",
            "peak_day": _day(peak["started_ms"]) if peak else None,
            "current": rows[-1]["rank"] if rows else ""}


def matchup_stats(conn: sqlite3.Connection, deck: Optional[str] = None, ranked_only: bool = False) -> list[dict]:
    """My deck vs each opponent deck (the guesser's settled call)."""
    rows = [r for r in match_rows(conn, deck=deck, ranked_only=ranked_only) if r["result"] in ("win", "loss")]
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((_deck_label(r), r["opp_deck"] or UNCLEAR), []).append(r)
    out = [{"deck": k[0], "opponent": k[1], **_wl(v),
            "on_play": _wl([r for r in v if r["on_play_g1"] == 1]),
            "on_draw": _wl([r for r in v if r["on_play_g1"] == 0])} for k, v in groups.items()]
    out.sort(key=lambda d: (d["deck"], -d["matches"], d["opponent"]))
    return out


# ---------------- text ----------------
def _pct(d: dict) -> str:
    return f"{100 * d['winrate']:.0f}%" if d["winrate"] is not None else "-"


def _rec(d: dict) -> str:
    return f"{d['wins']}-{d['losses']}" if d["matches"] else "-"


def _table(head: list[str], body: list[list]) -> str:
    widths = [max(len(str(x)) for x in col) for col in zip(head, *body)] if body else [len(h) for h in head]
    line = lambda cells: "  ".join(str(c).ljust(w) for c, w in zip(cells, widths)).rstrip()
    return "\n".join([line(head), line(["-" * w for w in widths])] + [line(b) for b in body])


def _date(d: Optional[dt.date]) -> str:
    return d.strftime("%b %d").replace(" 0", " ") if d else "?"


def render_decks(stats: list[dict], show_versions: bool = True) -> str:
    body = [[_clip(d["deck"], 32), d["matches"], _rec(d), _pct(d), f"{_rec(d['on_play'])} {_pct(d['on_play'])}",
             f"{_rec(d['on_draw'])} {_pct(d['on_draw'])}", len(d["versions"]), _date(d["last"])] for d in stats]
    out = [_table(["Deck", "Matches", "W-L", "Win%", "On play", "On draw", "Versions", "Last played"], body)]
    if show_versions:
        for d in stats:
            if len(d["versions"]) < 2:
                continue
            out.append(f"\n{d['deck']}: versions")
            vb = [[f"v{v['version']}", f"{_date(v['first'])} - {_date(v['last'])}", _rec(v), _pct(v),
                   _clip(v["changes"] or ("first list" if v["version"] == 1 else "(list unknown)"), 70)]
                  for v in d["versions"]]
            out.append(_table(["Ver", "Played", "W-L", "Win%", "Changes from the version before"], vb))
    return "\n".join(out)


def render_rank(h: dict) -> str:
    if not h["days"]:
        return "No ranked matches with a rank yet."
    body = []
    for d in h["days"]:
        sv, ev = rank_value(d["start"]), rank_value(d["end"])
        move = "" if sv is None or ev is None or sv == ev else ("up" if ev > sv else "down")
        body.append([_date(d["day"]), d["start"], d["end"] + ("" if d["end_known"] else " *"),
                     move, _rec(d), _pct(d)])
    out = _table(["Day", "Started", "Ended", "", "W-L", "Win%"], body)
    return out + ("\n* rank going into the day's last ranked match (Arena logs the rank before each match)."
                  f"\n\nPeak: {h['peak']} ({_date(h['peak_day'])}).")


def render_matchups(stats: list[dict]) -> str:
    body = [[_clip(d["deck"], 28), _clip(d["opponent"], 30), d["matches"], _rec(d), _pct(d),
             f"{_rec(d['on_play'])}", f"{_rec(d['on_draw'])}"] for d in stats]
    return _table(["My deck", "Opponent deck", "Matches", "W-L", "Win%", "Play", "Draw"], body)
