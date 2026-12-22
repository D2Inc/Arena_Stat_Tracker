"""Match history from the game database: query and plain-text table."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Optional

from ..gametypes import GameType, classify, queue_label


def type_matches(t: GameType, wanted: str) -> bool:
    """Is this the game type asked for? "standard bo3", "bo3", "historic", or "draft" for every draft."""
    words = wanted.lower().replace("-", " ").split()
    bo = [w for w in words if w in ("bo1", "bo3", "bo5")]
    fmt = " ".join(w for w in words if w not in bo)
    mine = t.format.lower().replace("-", " ")
    return (not bo or f"bo{t.best_of}" in bo) and (not fmt or fmt == mine or (fmt == "draft" and mine.endswith(" draft")))


def match_rows(conn: sqlite3.Connection, deck: Optional[str] = None, since: Optional[dt.date] = None,
               ranked_only: bool = False, limit: Optional[int] = None,
               game_type: Optional[str] = None) -> list[dict]:
    """Matches newest first, each as a plain dict. ``game_type``: "standard bo3", "bo1", "historic"..."""
    sql = "SELECT * FROM matches WHERE 1=1"
    args: list = []
    if deck:
        sql += " AND (deck_name LIKE ? OR my_archetype LIKE ?)"
        args += [f"%{deck}%", f"%{deck}%"]
    if since:
        ms = int(dt.datetime.combine(since, dt.time()).timestamp() * 1000)
        sql += " AND started_ms >= ?"
        args.append(ms)
    if ranked_only:
        sql += " AND ranked = 1"
    sql += " ORDER BY started_ms DESC, match_id DESC"
    out = []
    for r in conn.execute(sql, args):
        d = dict(r)
        res = d["match_result"]
        if res in ("", "unfinished", None):
            res = "win" if d["game_wins"] > d["game_losses"] else ("loss" if d["game_losses"] > d["game_wins"] else "unfinished")
        d["result"] = res
        t = classify(d["event_id"] or "", d["best_of"])
        d["best_of"], d["format"], d["type"], d["type_key"] = t.best_of, t.format, t.label, t.key
        d["queue"] = queue_label(d["event_id"] or "", d["best_of"])
        if game_type and not type_matches(t, game_type):
            continue
        out.append(d)
        if limit and len(out) >= limit:
            break
    return out


def _when(ms: Optional[int]) -> str:
    if not ms:
        return "?"
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%b %d %H:%M").replace(" 0", " ")


def _clip(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def summary(rows: list[dict]) -> str:
    def wl(rs):
        w = sum(r["result"] == "win" for r in rs)
        l = sum(r["result"] == "loss" for r in rs)
        pct = f" ({100 * w / (w + l):.0f}%)" if w + l else ""
        return f"{w}-{l}{pct}"
    ranked = [r for r in rows if r["ranked"]]
    return f"{len(rows)} match(es): {wl(rows)}" + (f"; ranked {wl(ranked)}" if ranked else "")


def render_table(rows: list[dict]) -> str:
    head = ["When", "Queue", "My deck", "Opponent deck", "G1", "Games", "Result", "Rank"]
    body = []
    for r in rows:
        my = r["deck_name"] or (f"~{r['my_archetype']}" if r["my_archetype"] else "?")
        g1 = {1: "play", 0: "draw"}.get(r["on_play_g1"], "?")
        games = f"{r['game_wins']}-{r['game_losses']}" if r["best_of"] and r["best_of"] > 1 else ""
        body.append([_when(r["started_ms"]), r["queue"], _clip(my, 28), _clip(r["opp_deck"] or "unclear", 24),
                     g1, games, r["result"].upper() if r["result"] in ("win", "loss") else r["result"],
                     r["rank"] or ""])
    widths = [max(len(str(x)) for x in col) for col in zip(head, *body)] if body else [len(h) for h in head]
    line = lambda cells: "  ".join(str(c).ljust(w) for c, w in zip(cells, widths)).rstrip()
    out = [line(head), line(["-" * w for w in widths])] + [line(b) for b in body]
    return "\n".join(out)
