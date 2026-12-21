"""Match history from the game database: query and plain-text table."""

from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Optional

QUEUES = (("Traditional_Ladder", "Ranked Bo3"), ("Ladder", "Ranked"), ("Traditional_Play", "Play Bo3"),
          ("Play", "Play"), ("Ranked", "Ranked"))


def queue_label(event_id: str) -> str:
    for marker, label in QUEUES:
        if event_id == marker or event_id.startswith(marker + "_") or event_id.endswith(marker):
            return label
    return event_id or "?"


def match_rows(conn: sqlite3.Connection, deck: Optional[str] = None, since: Optional[dt.date] = None,
               ranked_only: bool = False, limit: Optional[int] = None) -> list[dict]:
    """Matches newest first, each as a plain dict."""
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
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    out = []
    for r in conn.execute(sql, args):
        d = dict(r)
        res = d["match_result"]
        if res in ("", "unfinished", None):
            res = "win" if d["game_wins"] > d["game_losses"] else ("loss" if d["game_losses"] > d["game_wins"] else "unfinished")
        d["result"] = res
        d["queue"] = queue_label(d["event_id"] or "")
        out.append(d)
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
