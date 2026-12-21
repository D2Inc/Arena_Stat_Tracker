"""The stat tracker dashboard: one HTML page built from the game database.

``arena-dashboard`` writes ``<data dir>\\tracker\\dashboard.html`` and opens it in your browser.
The watcher rebuilds it after each game once it exists, and the page reloads itself every
minute, so an open tab stays current. Everything is in the one file: no server, no web
requests, no account, no Claude.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import sqlite3
from typing import Optional

from . import FAN_NOTICE, db
from .history import match_rows
from .stats import (STYLE_LABELS, STYLES, _deck_label, _wl, current_session, deck_stats, matchup_stats,
                    rank_history, rank_value, style_overrides, style_summary)
from .update import store_package

SECTIONS = [("overview", "Overview"), ("meta", "Meta"), ("history", "Match history"), ("decks", "Decks"), ("rank", "Rank"),
            ("luck", "Land luck"), ("lab", "Lab vs real"), ("guesser", "Deck guesser"), ("allstats", "All stats")]


def lab_available() -> bool:
    """Lab vs real needs Matchup Lab (arena_stat_tracker.matchup), which isn't part of every install."""
    import importlib.util
    try:
        return importlib.util.find_spec("arena_stat_tracker.matchup") is not None
    except (ImportError, ValueError):
        return False


def sections() -> list[tuple[str, str]]:
    """The sections this install shows."""
    hidden = set()
    if not lab_available():
        hidden.add("lab")
    if store_package():
        hidden.add("guesser")       # the Store version has no live deck guess to score
    return [s for s in SECTIONS if s[0] not in hidden]


def dashboard_path() -> str:
    return os.path.join(os.path.dirname(db.db_path()), "dashboard.html")


# ---------------- data ----------------
def _pct(x: Optional[float]) -> str:
    return f"{100 * x:.0f}%" if x is not None else "-"


def _rec(d: dict) -> str:
    return f"{d['wins']}-{d['losses']}" if d["matches"] else "-"


def _rec_pct(d: dict) -> str:
    return f"{_rec(d)} ({_pct(d['winrate'])})" if d["matches"] else "-"


def _day(d: Optional[dt.date]) -> str:
    return d.strftime("%b %d").replace(" 0", " ") if d else "?"


def _when(ms: Optional[int]) -> str:
    if not ms:
        return "?"
    t = dt.datetime.fromtimestamp(ms / 1000)
    return t.strftime("%b %d, %I:%M %p").replace(" 0", " ")


def _short_rank(r: str) -> str:
    return (r or "").replace("Platinum", "Plat")


def _shuffle_recs(conn: sqlite3.Connection, keys: Optional[set] = None) -> list:
    from ..shuffle.collect import GameRecord
    out = []
    for mid, gn, js in conn.execute("SELECT match_id, game_number, shuffle_json FROM games "
                                    "WHERE shuffle_json IS NOT NULL ORDER BY started_ms"):
        if keys is None or mid in keys:
            out.append(GameRecord.from_dict(json.loads(js)))
    return out


def _acc_games(conn: sqlite3.Connection) -> list:
    from ..accuracy.collect import AccuracyGame
    return [AccuracyGame.from_dict(json.loads(js)) for (js,) in
            conn.execute("SELECT accuracy_json FROM games WHERE accuracy_json IS NOT NULL ORDER BY started_ms")]


def _luck(conn: sqlite3.Connection, match_ids: set) -> dict:
    try:
        from ..shuffle.analyze import tally
        return tally(_shuffle_recs(conn, match_ids))
    except Exception:
        return {}


def _luck_word(t: dict) -> tuple[str, str]:
    """'Normal' / 'Unlucky' / 'Lucky' from the screw and flood tallies (p < 0.05 counts)."""
    if not t or not t.get("games"):
        return "No data", "Play a few games first"
    screw, flood = t.get("screw") or {}, t.get("flood") or {}
    s = f"{screw.get('count', 0)} screw games, {screw.get('expected', 0):.0f} expected from a fair shuffle"
    for k in (screw, flood):
        if k.get("p") is not None and k["p"] < 0.05 and k.get("count", 0) > k.get("expected", 0):
            return "Unlucky", s
    return "Normal", s


_ODD_NAMES = {"screw": "Too few lands (mana screw)", "flood": "Too many lands (flood)", "odd": "Odd draws"}


def odd_results(recs: list) -> list[str]:
    """Only the land-luck results that look unusual, as plain sentences ([] when all is normal).

    Flood / screw / odd-draw counts: chance under 0.05 (at least 2 games judged). The full
    shuffle checks (opening hands, every draw, ...): chance under 0.01 with enough data."""
    out: list[str] = []
    if not recs:
        return out
    try:
        from ..shuffle.analyze import analyze, tally
        t = tally(recs)
        for key, name in _ODD_NAMES.items():
            k = t.get(key) or {}
            if k.get("judged", 0) >= 2 and k.get("p") is not None and k["p"] < 0.05:
                more = "more" if k["count"] > k["expected"] else "fewer"
                out.append(f"{name}: {k['count']} of {k['judged']} games, {more} than the "
                           f"{k['expected']:.1f} a fair shuffle gives (chance {k['p']:.3f})")
        for c in analyze(recs).overall:
            if c.enough and c.p < 0.01:
                unit = f" {c.unit}" if c.unit else ""
                out.append(f"{c.title}: {c.observed:.0f}{unit} vs {c.expected:.1f} expected "
                           f"from a fair shuffle (chance {c.p:.3f})")
    except Exception:
        pass
    return out


def _scope(conn: sqlite3.Connection, label: str, since: Optional[dt.date], ranked: bool) -> dict:
    rows = [r for r in match_rows(conn, since=since, ranked_only=ranked) if r["result"] in ("win", "loss")]
    life = _wl(rows)
    play = _wl([r for r in rows if r["on_play_g1"] == 1])
    draw = _wl([r for r in rows if r["on_play_g1"] == 0])
    ranked_rows = sorted((r for r in rows if r["ranked"] and r["rank"]), key=lambda r: r["started_ms"] or 0)
    peak = max(ranked_rows, key=lambda r: rank_value(r["rank"]) or -1, default=None)
    first = ranked_rows[0]["rank"] if ranked_rows else ""
    luck = _luck(conn, {r["match_id"] for r in rows})
    sess = current_session(rows)
    sess_ids = {r["match_id"] for r in sess}
    all_recs = _shuffle_recs(conn, {r["match_id"] for r in rows})
    odd = odd_results(all_recs)
    sess_odd = odd_results([r for r in all_recs if r.match_id in sess_ids])
    decks = {}
    for r in rows:
        decks.setdefault(_deck_label(r), []).append(r)
    deck_rows = sorted(({"deck": k, **_wl(v), "on_play": _wl([r for r in v if r["on_play_g1"] == 1]),
                         "on_draw": _wl([r for r in v if r["on_play_g1"] == 0]),
                         "last": max(r["started_ms"] or 0 for r in v)} for k, v in decks.items()),
                       key=lambda d: (-d["matches"], d["deck"]))
    top = deck_rows[0]["deck"] if deck_rows else ""
    mu: dict = {}
    for r in rows:
        if _deck_label(r) == top:
            mu.setdefault(r["opp_deck"] or "", []).append(r)
    unclear = len(mu.pop("", []))
    mu_rows = sorted(({"opp": k, **_wl(v)} for k, v in mu.items()), key=lambda d: (-d["matches"], d["opp"]))
    return {"label": label, "record": life, "play": play, "draw": draw,
            "rank": ranked_rows[-1]["rank"] if ranked_rows else "", "first_rank": first,
            "peak": peak["rank"] if peak else "", "luck": luck, "decks": deck_rows, "top_deck": top,
            "session": _wl(sess), "session_start": sess[0]["started_ms"] if sess else 0,
            "session_play": _wl([r for r in sess if r["on_play_g1"] == 1]),
            "session_draw": _wl([r for r in sess if r["on_play_g1"] == 0]),
            "odd": odd, "session_odd": sess_odd,
            "matchups": mu_rows, "unclear": unclear,
            "recent": sorted(rows, key=lambda r: -(r["started_ms"] or 0))[:8],
            "last_ms": max((r["started_ms"] or 0 for r in rows), default=0)}


def build_data(conn: sqlite3.Connection, today: Optional[dt.date] = None) -> dict:
    today = today or dt.date.today()
    week = today - dt.timedelta(days=today.weekday())
    data = {"built": dt.datetime.now(), "scopes": {
        "all": _scope(conn, "All time", None, False),
        "week": _scope(conn, "This week", week, False),
        "ranked": _scope(conn, "Ranked only", None, True)}}
    data["history"] = [r for r in match_rows(conn)]
    ov = style_overrides()
    sess = current_session(data["history"])
    data["history_stats"] = {"all": style_summary(data["history"], ov), "session": style_summary(sess, ov),
                             "session_start": sess[0]["started_ms"] if sess else 0}
    data["decks"] = deck_stats(conn)
    data["rank"] = rank_history(conn)
    data["matchups"] = matchup_stats(conn)
    acc = _acc_games(conn)
    data["lab"] = _lab(acc, [d["deck"] for d in data["decks"][:6]])
    data["guesser"] = _guesser(acc, week, today)
    data["all"] = _all_stats(conn, acc, today)
    data["meta"] = meta_view(conn)
    return data


def meta_view(conn: sqlite3.Connection, meta_path: Optional[str] = None) -> dict:
    """The Standard meta from the deck guesser's MTGGoldfish cache, next to your own games:
    how often you met each deck and your record against it. No Untapped data."""
    try:
        from ..guesser.meta import load_meta
        meta = load_meta(meta_path, include_custom=False)
    except Exception:
        return {"decks": [], "source": "", "age_days": None, "faced_total": 0, "off_meta": None}
    rows = [r for r in match_rows(conn) if r["result"] in ("win", "loss")]
    called = [r for r in rows if r["opp_deck"]]
    faced: dict[str, list[dict]] = {}
    for r in called:
        faced.setdefault(r["opp_deck"].lower(), []).append(r)
    decks = []
    for i, a in enumerate(sorted(meta.archetypes, key=lambda a: -a.meta_share), 1):
        mine = faced.pop(a.name.lower(), [])
        decks.append({"rank": i, "name": a.name, "colors": a.colors, "share": a.meta_share,
                      "faced": len(mine), "faced_share": len(mine) / len(called) if called else None,
                      "record": _wl(mine), "key_cards": a.key_cards[:4]})
    off = faced.pop("off-meta deck", [])
    return {"decks": decks, "source": meta.source or "MTGGoldfish", "age_days": meta.age_days,
            "faced_total": len(called), "off_meta": {"faced": len(off), "record": _wl(off)},
            "others": sorted(({"name": k, "faced": len(v), "record": _wl(v)} for k, v in faced.items()),
                             key=lambda d: -d["faced"])}


def _all_stats(conn: sqlite3.Connection, acc: list, today: dt.date) -> dict:
    """Every stat the other tools collect, for the All stats section (shuffle checks, streaks,
    play/draw, mulligans, opening hands, time of day)."""
    out: dict = {}
    recs = _shuffle_recs(conn)
    try:
        from ..recap.build import Period, recap
        out["recap"] = recap(recs, Period(dt.date(2000, 1, 1), today, "all"), acc, lifetime=recs)
    except Exception:
        out["recap"] = {}
    try:
        from ..shuffle.analyze import analyze
        a = analyze(recs)
        out["checks"] = [c.to_dict() for c in a.overall]
        out["after_streak"] = a.win_rates
        out["play_draw"] = a.play_draw
        out["games"] = a.games
    except Exception:
        out.update(checks=[], after_streak=[], play_draw=[], games=0)
    return out


def _lab(acc: list, decks: list[str]) -> list[dict]:
    try:
        from ..matchup.grid import load_history
        from ..recap.simvsreal import compare
        hist = load_history()
    except Exception:
        return []
    out = []
    for d in decks:
        try:
            c = compare(d, acc, history=hist)
        except Exception:
            continue
        if c["sim_opponents"]:
            out.append(c)
    return out


def _guesser(acc: list, week: dt.date, today: dt.date) -> dict:
    try:
        from ..overlay.guessscore import GuessScore
        from ..recap.build import Period
        from .. import paths
        gs = GuessScore(os.path.join(paths.data_dir(), "overlay", "guesses.jsonl"))
        life = gs.score(Period(dt.date(2000, 1, 1), today, "all"), acc)
        wk = gs.score(Period(week, today, "week"), acc)
        return {"all": life, "week": wk}
    except Exception:
        return {"all": None, "week": None}


# ---------------- HTML ----------------
E = html.escape

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0d121b;color:#e6ebf2;font:14px/1.45 Inter,"Segoe UI",system-ui,sans-serif}
a{color:#7fb0ff}a:hover{color:#a9c9ff}
.wrap{min-height:100vh;display:flex;flex-wrap:wrap}
nav{flex:1 1 200px;max-width:240px;padding:24px 16px;display:flex;flex-direction:column;gap:4px;border-right:1px solid #1e2736}
.brand{font-size:20px;font-weight:700;color:#fff;padding:0 14px 18px}
nav button{all:unset;cursor:pointer;display:block;padding:10px 14px;border-radius:8px;color:#aab4c3}
nav button[aria-current=true]{background:#1d2a3f;color:#fff;font-weight:600}
nav button:focus-visible,.pill:focus-visible{outline:2px solid #7fb0ff}
.foot{margin-top:auto;padding:14px;font-size:12px;color:#8d98aa}
main{flex:999 1 560px;min-width:0;padding:28px 32px;display:flex;flex-direction:column;gap:22px;max-width:1180px}
h1{margin:0;font-size:28px;color:#fff}h2{margin:0;font-size:16px;font-weight:600;color:#fff}
.sub{font-size:14px;color:#aab4c3}.muted{font-size:13px;color:#aab4c3}
.head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{background:transparent;color:#aab4c3;border:1px solid #2d3a50;border-radius:8px;padding:10px 14px;font:inherit;cursor:pointer}
.pill[aria-pressed=true]{background:#1d2a3f;color:#e6ebf2}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}
.kpi,.card{background:#151c28;border:1px solid #263041;border-radius:12px}
.kpi{padding:18px 20px;display:flex;flex-direction:column;gap:6px}
.kl{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#8d98aa}
.kb{font-size:30px;font-weight:700;color:#fff}.blue{color:#7fb0ff}.green{color:#5fd39a}.red{color:#ff8a7a}
.row{display:flex;flex-wrap:wrap;gap:14px}
.card{padding:20px;display:flex;flex-direction:column;gap:14px;min-width:0}
.big{flex:2 1 520px}.small{flex:1 1 300px}
.scroll{overflow-x:auto}
.matches td:nth-child(3),.matches td:nth-child(4){white-space:normal;overflow-wrap:anywhere;min-width:96px}
.matches th,.matches td{padding-left:8px;padding-right:8px}
.small tbody th{white-space:normal}.small th,.small td{padding-left:8px;padding-right:8px}
main>section,.scope{display:flex;flex-direction:column;gap:18px}
table{width:100%;border-collapse:separate;border-spacing:0}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid #263041;white-space:nowrap}
thead th{color:#8d98aa;font-weight:500}tbody th{font-weight:600}
tbody tr:last-child>*{border-bottom:none}
.bars{display:flex;align-items:flex-end;gap:12px;height:200px}
.bar{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;min-width:0}
.bar i{display:block;width:100%;max-width:56px;background:#4c8dff;border-radius:6px 6px 0 0}
.bar b{font-size:12px;color:#cfd7e3}.bar span{font-size:12px;color:#aab4c3}
[hidden]{display:none!important}
"""

JS = """
const show=(id)=>{if(!document.getElementById(id))id='overview';document.querySelectorAll('main>section').forEach(s=>s.hidden=s.id!==id);
document.querySelectorAll('nav button').forEach(b=>b.setAttribute('aria-current',b.dataset.s===id));};
const scope=(id)=>{document.querySelectorAll('.scope').forEach(s=>s.hidden=s.dataset.scope!==id);
document.querySelectorAll('.pill').forEach(b=>b.setAttribute('aria-pressed',b.dataset.scope===id));};
document.querySelectorAll('nav button').forEach(b=>b.addEventListener('click',()=>{show(b.dataset.s);
sessionStorage.setItem('s',b.dataset.s)}));
document.querySelectorAll('.pill').forEach(b=>b.addEventListener('click',()=>{scope(b.dataset.scope);
sessionStorage.setItem('scope',b.dataset.scope)}));
show(sessionStorage.getItem('s')||'overview');scope(sessionStorage.getItem('scope')||'all');
"""


def _table(head: list[str], rows: list[list[str]], row_header: bool = True) -> str:
    """Cells are HTML already escaped by the caller."""
    th = "".join(f'<th scope="col">{h}</th>' for h in head)
    body = []
    for r in rows:
        cells = [f'<th scope="row">{r[0]}</th>' if row_header else f"<td>{r[0]}</td>"]
        cells += [f"<td>{c}</td>" for c in r[1:]]
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f'<div class="scroll"><table><thead><tr>{th}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def _result(r: str) -> str:
    return {"win": '<b class="green">WIN</b>', "loss": '<b class="red">LOSS</b>'}.get(r, E(r))


def _kpi(label: str, big: str, sub: str, cls: str = "") -> str:
    return f'<div class="kpi"><div class="kl">{label}</div><div class="kb {cls}">{big}</div><div class="sub">{sub}</div></div>'


MATCH_COLS = ["When", "Queue", "My deck", "Opponent deck", "Game 1", "Games", "Result", "Rank"]


def _match_table(rows: list[dict]) -> str:
    """Matches, newest first. The Games column (2-1...) only shows when there's a best-of-three."""
    keep = [i for i, c in enumerate(MATCH_COLS) if c != "Games" or any((r["best_of"] or 1) > 1 for r in rows)]
    return '<div class="matches">' + _table([MATCH_COLS[i] for i in keep],
                                            [[r[i] for i in keep] for r in _match_rows(rows)], row_header=False) + "</div>"


def _match_rows(rows: list[dict]) -> list[list[str]]:
    return [[E(_when(r["started_ms"])), E(r["queue"]), E(_deck_label(r)), E(r["opp_deck"] or "unclear"),
             {1: "Play", 0: "Draw"}.get(r["on_play_g1"], "?"),
             f"{r['game_wins']}-{r['game_losses']}" if (r["best_of"] or 1) > 1 else "",
             _result(r["result"]), E(_short_rank(r["rank"]))] for r in rows]


def _rank_bars(days: list[dict]) -> str:
    if not days:
        return '<div class="muted">No ranked matches yet.</div>'
    vals = [rank_value(d["end"]) or 0 for d in days[-8:]]
    lo = min(vals) - 1
    hi = max(max(vals) - lo, 1)
    bars = "".join(f'<div class="bar"><b>{E(_short_rank(d["end"]))}</b><i style="height:{int(20 + 110 * (v - lo) / hi)}px"></i>'
                   f'<span>{_day(d["day"])}</span><span>{_rec(d)}</span></div>' for d, v in zip(days[-8:], vals))
    return f'<div class="bars">{bars}</div>'


def _overview(s: dict, rank: dict) -> str:
    rec = s["record"]
    rank_sub = (f"Peak {E(s['peak'])}. Started at {E(s['first_rank'])}" if s["rank"] else "No ranked matches")
    k = (_kpi("Record", _rec(rec), f"{_pct(rec['winrate'])} over {rec['matches']} matches")
         + _kpi("Rank", E(s["rank"] or "-"), rank_sub, "blue")
         + _kpi("Play vs draw", f"{_pct(s['play']['winrate'])} / {_pct(s['draw']['winrate'])}",
                f"{_rec(s['play'])} on the play, {_rec(s['draw'])} on the draw")
         + _kpi("This session", _rec(s["session"]),
                f"{_pct(s['session']['winrate'])} since {E(_when(s['session_start']))}" if s["session_start"]
                else "No games yet"))
    odd = [("", x) for x in s["odd"]] + [("This session: ", x) for x in s["session_odd"] if x not in s["odd"]]
    odd_card = ('<div class="card odd"><h2>Odd results</h2><ul>'
                + "".join(f"<li>{E(a + b)}</li>" for a, b in odd)
                + '</ul><div class="muted">Results a fair shuffle rarely gives. Land luck shows only when '
                  'something looks unusual; the Land luck page has the full numbers.</div></div>') if odd else ""
    decks = _table(["Deck", "Matches", "W-L", "Win%", "On play", "On draw", "Last played"],
                   [[E(d["deck"]), str(d["matches"]), _rec(d), f"<b>{_pct(d['winrate'])}</b>", _rec(d["on_play"]),
                     _rec(d["on_draw"]), _day(dt.date.fromtimestamp(d["last"] / 1000) if d["last"] else None)]
                    for d in s["decks"][:6]])
    recent = _match_table(s["recent"])
    mu = _table(["Opponent deck", "Matches", "W-L", "Win%"],
                [[E(m["opp"]), str(m["matches"]), _rec(m), f"<b>{_pct(m['winrate'])}</b>"] for m in s["matchups"][:6]])
    return (f'<div class="kpis">{k}</div>{odd_card}<div class="row"><div class="card big"><h2>Your decks</h2>{decks}</div>'
            f'<div class="card small"><h2>Rank by day</h2>{_rank_bars(rank["days"])}'
            f'<div class="muted">Rank at the end of each day.</div></div></div>'
            f'<div class="row"><div class="card big"><h2>Recent matches</h2>{recent}</div>'
            f'<div class="card small"><h2>{E(s["top_deck"] or "Top deck")} vs</h2>{mu}'
            f'<div class="muted">Worked out from the cards they showed. {s["unclear"]} match(es) ended too early to call.</div></div></div>')


def _num(x, nd: int = 1) -> str:
    return "-" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def _wlp(d: Optional[dict]) -> str:
    if not d or not d.get("games"):
        return "-"
    return f"{d['wins']}-{d['losses']} ({_pct(d.get('winrate'))})"


def _check_row(c: dict) -> list:
    """One Shuffle checks row. Mulligans have no fair-shuffle number (they depend on your
    keeps), and the card check compares a chi-square with its degrees of freedom."""
    if c.get("key") == "mulligans":
        rate = c["observed"] / c["n"] if c.get("n") else None
        return [E(c["title"]), f"{c['n']} games", f"{_num(c['observed'], 0)} ({_pct(rate)})",
                "depends on your keeps", "-", "not a shuffle test"]
    if c.get("key") == "cards":
        return [E(c["title"]), f"{c['n']} draws", f"chi-square {_num(c['observed'])}",
                f"df {_num(c['expected'], 0)}", f"{c['p']:.2f}", E(c["verdict"])]
    return [E(c["title"]), str(c["n"]), _num(c["observed"]), _num(c["expected"]), f"{c['p']:.2f}",
            E(c["verdict"])]


def _all_html(a: dict) -> str:
    r = a.get("recap") or {}
    cards = []
    checks = [_check_row(c) for c in a.get("checks", [])]
    if checks:
        cards.append('<div class="card"><h2>Shuffle checks</h2>' + _table(
            ["Check", "Sample", "Yours", "Fair shuffle", "Chance (p)", "Verdict"], checks)
            + '<div class="muted">Chance = how often a fair shuffle gives a gap this big. Under 0.05 is unusual.</div></div>')
    mull = r.get("mulligans") or {}
    oh = r.get("opening_hands") or {}
    dr = r.get("draws") or {}
    st = r.get("streaks") or {}
    rk = r.get("rank") or {}
    tm = r.get("time") or {}
    basics = [["Record", _wlp(r.get("record"))], ["On the play", _wlp(r.get("on_play"))],
              ["On the draw", _wlp(r.get("on_draw"))],
              ["Games with a mulligan", f"{mull.get('games', 0)}: {_wlp(mull.get('record'))}"],
              ["Kept 7", _wlp(mull.get("kept_seven"))],
              ["Lands in opening 7 (average)", f"{_num(oh.get('avg_lands'), 2)} (fair shuffle {_num(oh.get('fair_avg'), 2)})"],
              ["Lands drawn after the opener", f"{_num(dr.get('lands'), 0)} of {dr.get('draws', 0)} (fair shuffle {_num(dr.get('fair_lands'), 0)})"],
              ["Stuck on lands (screw)", f"{(r.get('screw') or {}).get('count', 0)} games, {_wlp((r.get('screw') or {}).get('record'))}"],
              ["Flooded", f"{(r.get('flood') or {}).get('count', 0)} games"],
              ["Best win streak / worst loss streak", f"{st.get('best_win', 0)} / {st.get('worst_loss', 0)}"],
              ["Rank start / now / peak", f"{E(rk.get('start') or '-')} / {E(rk.get('end') or '-')} / {E(rk.get('peak') or '-')}"],
              ["Days played", str(tm.get("active_days", 0))]]
    cards.append('<div class="card"><h2>Your numbers</h2>' + _table(["Stat", "Value"], basics) + "</div>")
    kl = r.get("kept_lands") or {}
    if kl:
        cards.append('<div class="card"><h2>Win rate by lands in the hand you kept</h2>' + _table(
            ["Lands kept", "Record"], [[E(k), _wlp(v)] for k, v in sorted(kl.items(), key=lambda kv: int(kv[0]))]) + "</div>")
    pd = a.get("play_draw") or []
    if pd:
        cards.append('<div class="card"><h2>Play vs draw, in detail</h2>' + _table(
            ["", "Games", "Win%", "Mulligan rate", "Lands drawn (fair)"],
            [[E(x["label"]), str(x["games"]), _pct(x.get("rate")), _pct(x.get("mulligan_rate")),
              f"{_num(x.get('lands_drawn'), 0)} ({_num(x.get('lands_expected'), 0)})"] for x in pd]) + "</div>")
    ws = a.get("after_streak") or []
    if ws:
        cards.append('<div class="card"><h2>Win rate after win streaks</h2>' + _table(
            ["Going in", "Matches", "Win%", "All other matches", "Chance (p)"],
            [[E(x["bucket"]), str(x["matches"]), _pct(x.get("rate")), _pct(x.get("others_rate")),
              f"{x['p']:.2f}" if x.get("p") is not None else "-"] for x in ws])
            + '<div class="muted">Tests whether Arena hands out losses after a run of wins.</div></div>')
    bh = r.get("by_hour") or {}
    if bh:
        cards.append('<div class="card"><h2>Win rate by hour of day</h2>' + _table(
            ["Hour", "Record"], [[f"{int(h) % 12 or 12} {'AM' if int(h) < 12 else 'PM'}", _wlp(v)]
                                 for h, v in sorted(bh.items(), key=lambda kv: int(kv[0]))]) + "</div>")
    bd = r.get("by_day") or {}
    if bd:
        cards.append('<div class="card"><h2>Record by day</h2>' + _table(
            ["Day", "Record"], [[E(d), _wlp(v)] for d, v in sorted(bd.items(), reverse=True)]) + "</div>")
    return "".join(cards)


def render_html(data: dict) -> str:
    sc = data["scopes"]
    last = sc["all"]["last_ms"]
    pills = "".join(f'<button class="pill" data-scope="{k}" aria-pressed="false">{E(v["label"])}</button>'
                    for k, v in sc.items())
    scopes = "".join(f'<div class="scope" data-scope="{k}">{_overview(v, data["rank"])}</div>' for k, v in sc.items())
    nav = "".join(f'<button data-s="{k}">{E(v)}</button>' for k, v in sections())

    def section(sid: str, title: str, sub: str, body: str, extra: str = "") -> str:
        return (f'<section id="{sid}" hidden><div class="head"><div><h1>{E(title)}</h1><div class="sub">{sub}</div>'
                f'</div>{extra}</div>{body}</section>')

    overview = section("overview", "Overview",
                       f"Standard, every queue. Last game {E(_when(last))}." if last else "No games yet.",
                       scopes, f'<div class="pills">{pills}</div>')
    hs = data["history_stats"]

    def _cell(d: dict) -> str:
        if not d["matches"]:
            return "0 matches"
        return (f"<b>{d['matches']} match{'es' if d['matches'] != 1 else ''}</b> &middot; "
                f"{_rec(d)} &middot; {_pct(d['winrate'])} won")
    sess_head = f"This session (since {_when(hs['session_start'])})" if hs["session_start"] else "This session"
    lines = ([("All matches", "record")] + [(f"vs {STYLE_LABELS[st]}", st) for st in STYLES]
             + [("vs off-meta / unclear", "unknown"), ("On the play", "play"), ("On the draw", "draw")])

    def _get(x: dict, k: str) -> dict:
        return x["styles"][k] if k in x["styles"] else x[k]
    hist_stats = ('<div class="card"><h2>Win rate</h2>' + _table(
        ["", "Overall", sess_head],
        [[E(name), _cell(_get(hs["all"], k)), _cell(_get(hs["session"], k))] for name, k in lines])
        + '<div class="muted">Deck styles are guessed from the opponent deck\'s name (worked out from the cards they showed); '
          'off-meta or unclear means it didn\'t match a known meta deck. A session is matches with no break over 2 hours. To change a deck\'s style, add it to '
          'tracker\\deck_styles.json, e.g. {"Azorius Momo": "control"}.</div></div>')
    hist = section("history", "Match history", f"{len(data['history'])} matches, newest first.",
                   hist_stats + f'<div class="card">{_match_table(data["history"])}</div>')
    deck_cards = [f'<div class="card">{_table(["Deck", "Matches", "W-L", "Win%", "On play", "On draw", "Versions", "Last played"], [[E(d["deck"]), str(d["matches"]), _rec(d), f"<b>{_pct(d['winrate'])}</b>", _rec_pct(d["on_play"]), _rec_pct(d["on_draw"]), str(len(d["versions"])), _day(d["last"])] for d in data["decks"]])}</div>']
    for d in data["decks"]:
        if len(d["versions"]) > 1:
            deck_cards.append(f'<div class="card"><h2>{E(d["deck"])}: versions</h2>' + _table(
                ["Version", "Played", "W-L", "Win%", "Changes from the version before"],
                [[f"v{v['version']}", f"{_day(v['first'])} - {_day(v['last'])}", _rec(v), _pct(v["winrate"]),
                  E(v["changes"] or ("first list" if v["version"] == 1 else "list unknown"))] for v in d["versions"]]) + "</div>")
    deck_cards.append('<div class="card"><h2>Every matchup</h2>' + _table(
        ["My deck", "Opponent deck", "Matches", "W-L", "Win%", "Play", "Draw"],
        [[E(m["deck"]), E(m["opponent"]), str(m["matches"]), _rec(m), _pct(m["winrate"]), _rec(m["on_play"]),
          _rec(m["on_draw"])] for m in data["matchups"]]) + "</div>")
    decks = section("decks", "Decks", "Arena copies like \u201cName (3)\u201d count with the original. "
                    "A changed list is a new version.", "".join(deck_cards))
    rk = data["rank"]
    rank_tbl = _table(["Day", "Started", "Ended", "W-L", "Win%"],
                      [[_day(d["day"]), E(d["start"]), E(d["end"]) + ("" if d["end_known"] else " *"), _rec(d),
                        _pct(d["winrate"])] for d in reversed(rk["days"])])
    rank = section("rank", "Rank", f"Peak {E(rk['peak'] or '-')} ({_day(rk['peak_day'])})." if rk["peak"] else "No ranked matches yet.",
                   f'<div class="card">{_rank_bars(rk["days"])}</div><div class="card">{rank_tbl}'
                   f'<div class="muted">* rank going into that day\'s last match. Ranks reset each month.</div></div>')
    lk = sc["all"]["luck"] or {}
    lrows = []
    for key, name in (("screw", "Too few lands (screw)"), ("flood", "Too many lands (flood)"), ("odd", "Odd draws")):
        t = lk.get(key) or {}
        if t:
            lrows.append([E(name), str(t.get("count", 0)), f"{t.get('expected', 0):.1f}", str(t.get("judged", 0)),
                          f"{t['p']:.2f}" if t.get("p") is not None else "-"])
    luck = section("luck", "Land luck", "Your draws against what a fair shuffle gives the same deck.",
                   f'<div class="card">{_table(["What", "Your games", "Fair shuffle expects", "Games judged", "Chance (p)"], lrows)}'
                   f'<div class="muted">A chance under 0.05 would be unusual. Details: arena-shuffle.</div></div>')
    lab_cards = []
    for c in data["lab"]:
        rows = [[E(x["opp"]), f"{_pct(x['sim'])} ({x['sim_games']})" if x["sim"] is not None else "not simmed",
                 f"{x['real_wins']}-{x['real_losses']}" if x["real_wins"] + x["real_losses"] else "not met"]
                for x in c["rows"]]
        pred = f"Matchup Lab predicted {_pct(c['predicted'])}; real {_rec({**c['real'], 'matches': c['real']['wins'] + c['real']['losses']})} ({_pct(c['real']['winrate'])})."
        lab_cards.append(f'<div class="card"><h2>{E(c["deck"])}</h2><div class="sub">{pred}</div>'
                         f'{_table(["Opponent deck", "Sim win rate (games)", "Your Arena record"], rows)}</div>')
    lab = section("lab", "Lab vs real", "Forge sims from Matchup Lab next to your real results.",
                  "".join(lab_cards) or '<div class="card muted">No sims for your decks yet. Run one in Matchup Lab (arena-matchup).</div>')
    if not lab_available():
        lab = ""
    g = data["guesser"]

    def gs(x):
        return f"{x[0]} of {x[1]} ({_pct(x[0] / x[1])})" if x else "no scored games"
    guess = section("guesser", "Deck guesser", "Called = its top guess was the right deck by the end of the opponent's 2nd turn.",
                    f'<div class="kpis">{_kpi("All time", gs(g["all"]), "games with a sure answer")}'
                    f'{_kpi("This week", gs(g["week"]), "games with a sure answer")}</div>'
                    '<div class="muted">The guesser runs only when the watcher is started with --guess.</div>')
    if store_package():
        guess = ""
    mv = data["meta"]
    if mv["decks"]:
        age = mv["age_days"]
        when = (f"updated {age:.0f} day(s) ago" if age is not None and age >= 1 else "updated today") if age is not None else ""
        mrows = [[str(d["rank"]), E(d["name"]), E(d["colors"] or "-"), f"{100 * d['share']:.1f}%",
                  f"{d['faced']} ({_pct(d['faced_share'])})" if d["faced"] else "0",
                  _rec(d["record"]), f"<b>{_pct(d['record']['winrate'])}</b>" if d["record"]["matches"] else "-",
                  E(", ".join(d["key_cards"]))] for d in mv["decks"][:30]]
        om = mv["off_meta"]
        meta_body = (f'<div class="card">{_table(["#", "Deck", "Colors", "Meta share", "You faced it", "Your W-L", "Your win%", "Key cards"], mrows)}'
                     f'<div class="muted">Meta share is from {E(mv["source"])} ({E(when)}). "You faced it" counts matches '
                     f'where the cards they showed made their deck clear: {mv["faced_total"]} of your matches. Off-meta decks: '
                     f'{om["faced"]} ({_rec(om["record"])}).</div></div>')
    else:
        meta_body = ('<div class="card muted">No meta list yet. Run <b>arena-deck update</b> to download the '
                     'current Standard meta from MTGGoldfish, then reopen your stats.</div>')
    meta_sec = section("meta", "Meta", "The current Standard meta, and how you do against it.", meta_body)
    allstats = section("allstats", "All stats", "Every number the tracker collects, all time. Fair-shuffle "
                       "checks compare your games with what a fair shuffle gives the same decks.", _all_html(data["all"]))
    built = data["built"].strftime("%b %d, %I:%M %p").replace(" 0", " ")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60"><title>Arena Stat Tracker</title><style>{CSS}</style></head>
<body><div class="wrap"><nav aria-label="Dashboard sections"><div class="brand">Arena Stat Tracker</div>{nav}
<div class="foot">Private and free. Everything stays on this PC.<br>Updated {E(built)}.<br><br>{E(FAN_NOTICE)}</div></nav>
<main>{overview}{meta_sec}{hist}{decks}{rank}{luck}{lab}{guess}{allstats}</main></div><script>{JS}</script></body></html>
"""


def write_dashboard(conn: sqlite3.Connection, path: Optional[str] = None) -> str:
    path = path or dashboard_path()
    text = render_html(build_data(conn))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return path


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="arena-dashboard",
                                 description="Build your stats dashboard (an HTML page) and open it.")
    ap.add_argument("--update", action="store_true", help="read new games from your Arena logs first")
    ap.add_argument("--no-open", action="store_true", help="just write the page")
    ap.add_argument("--out", help=f"where to write it (default {dashboard_path()})")
    args = ap.parse_args(argv)
    if args.update:
        from ..recap.cli import _update
        _update()
    conn = db.connect()
    db.sync_files(conn)
    path = write_dashboard(conn, args.out)
    print(f"Dashboard: {path}")
    if not args.no_open:
        import webbrowser
        webbrowser.open("file:///" + os.path.abspath(path).replace("\\", "/").lstrip("/"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
