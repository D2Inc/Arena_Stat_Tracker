"""Turn tracker state into JSON snapshots (for the guesser/overlay) and readable text."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from ..cards import CardDB
from .state import Game, GameObject, Match, SeenCard, Tracker


def _name(cards: Optional[CardDB], grp_id: int) -> str:
    if not grp_id:
        return "?"
    return cards.name(grp_id) if cards else f"#{grp_id}"


def _obj(cards: Optional[CardDB], o: GameObject) -> dict:
    d: dict[str, Any] = {"id": o.instance_id, "grp_id": o.grp_id, "name": _name(cards, o.grp_id)}
    if "Creature" in o.card_types and o.power is not None:
        d["pt"] = f"{o.power}/{o.toughness if o.toughness is not None else '?'}"
    if o.tapped:
        d["tapped"] = True
    if o.is_token:
        d["token"] = True
    if o.has_summoning_sickness and "Creature" in o.card_types:
        d["sick"] = True
    if o.counters:
        d["counters"] = o.counters
    if o.attached_to:
        d["attached_to"] = o.attached_to
    d["types"] = o.card_types
    return d


def _seen(cards: Optional[CardDB], book: dict[int, SeenCard]) -> list[dict]:
    rows = sorted(book.values(), key=lambda s: (s.first_turn, s.name))
    return [{"grp_id": s.grp_id, "name": s.name or _name(cards, s.grp_id), "copies": s.copies,
             "first_turn": s.first_turn, "zones": sorted(s.zones),
             **({"revealed_only": True} if s.revealed_only else {})} for s in rows]


def game_snapshot(match: Match, game: Game, cards: Optional[CardDB], events: int = 15) -> dict:
    me, opp = game.my_seat, game.opponent_seat

    def player(seat: int) -> dict:
        p = game.players.get(seat)
        mp = match.players.get(seat)
        return {
            "seat": seat,
            "name": (mp.name if mp else "") or (p.name if p else ""),
            "life": p.life if p else None,
            "hand": game.zone_size(seat, "Hand"),
            "library": game.zone_size(seat, "Library"),
            "graveyard": [_name(cards, o.grp_id) for o in game.objects_in(seat, "Graveyard")],
            "exile": [_name(cards, o.grp_id) for o in game.objects_in(seat, "Exile") if o.grp_id],
            "battlefield": [_obj(cards, o) for o in game.battlefield(seat)],
            "mulligans": p.mulligans if p else 0,
        }

    mine = player(me)
    mine["hand_cards"] = [_obj(cards, o) for o in game.objects_in(me, "Hand")]
    mine["lands_played_this_turn"] = sum(1 for e in game.events
                                         if e.kind == "land" and e.seat == me and e.turn == game.turn)
    stack = []
    for z in game.zones.values():
        if z.zone_type == "Stack":
            for oid in z.object_ids:
                o = game.objects.get(oid)
                if o:
                    stack.append({"name": _name(cards, o.grp_id), "controller": o.controller,
                                  "kind": o.obj_type.replace("GameObjectType_", "")})
    decision = None
    d = game.decision
    if d is not None and not game.over:
        opts = []
        for a in d.actions:
            o = dict(a)
            obj = game.objects.get(a.get("instance_id") or 0)
            grp = a.get("grp_id") or (obj.grp_id if obj else 0)
            if grp:
                o["name"] = _name(cards, grp)
            opts.append(o)
        decision = {"kind": d.kind, "state_id": d.state_id, "msg_id": d.msg_id, "turn": d.turn, "phase": d.phase,
                    "meaningful": d.meaningful, "options": opts}
    return {
        "match_id": match.match_id,
        "event_id": match.event_id,
        "ranked": match.is_ranked,
        "game_number": game.game_number,
        "turn": game.turn,
        "phase": game.phase,
        "active_player": game.active_player,
        "my_turn": game.active_player == me,
        "starting_player": game.starting_player,
        "stage": game.stage,
        "won": game.won,
        "outcome": game.outcome,
        "me": mine,
        "opponent": player(opp),
        "stack": stack,
        "opponent_cards_seen": _seen(cards, game.opponent_seen),
        "opponent_tokens_seen": _seen(cards, game.opponent_tokens),
        "my_deck": [_name(cards, g) for g in game.my_deck],
        "recent_events": [e.text() for e in game.events[-events:]],
        "decision": decision,
        "draw_stats": _draw_stats(game, cards),
    }


def _draw_stats(game: Game, cards: Optional[CardDB]) -> Optional[dict]:
    """Lands drawn vs. a fair shuffle, next-draw odds (see arena_stat_tracker.shuffle.live)."""
    from ..shuffle.live import draw_stats

    seen: dict[int, bool] = {}
    for o in game.objects.values():
        if o.grp_id and o.card_types and o.obj_type == "GameObjectType_Card":
            seen[o.grp_id] = "Land" in o.card_types

    def is_land(grp: int) -> Optional[bool]:
        c = cards.get(grp) if cards else None
        if c is not None and c.types:
            return c.is_land
        return seen.get(grp)

    try:
        return draw_stats(game, is_land)
    except Exception:   # never let the extra panel numbers break the snapshot
        return None


def tracker_snapshot(tracker: Tracker, cards: Optional[CardDB]) -> dict:
    m, g = tracker.current_match, tracker.current_game
    name = getattr(tracker, "deck_name", "")
    if not m or not g:
        return {"in_game": False, "my_deck_name": name}
    snap = game_snapshot(m, g, cards)
    snap["in_game"] = not g.over
    snap["my_deck_name"] = name
    return snap


# ---------------- text ----------------

def _fmt_perm(o: dict) -> str:
    s = o["name"]
    if "pt" in o:
        s += f" {o['pt']}"
    if o.get("counters"):
        s += " [" + ", ".join(f"{k} x{v}" for k, v in o["counters"].items()) + "]"
    if o.get("tapped"):
        s += " (T)"
    return s


def board_text(snap: dict) -> str:
    if not snap.get("turn") and not snap.get("me"):
        return "Waiting for a game..."
    me, opp = snap["me"], snap["opponent"]
    lines = []
    tag = "RANKED" if snap.get("ranked") else (snap.get("event_id") or "")
    lines.append(f"Game {snap['game_number']}  Turn {snap['turn']}  {snap['phase']}  "
                 f"{'your turn' if snap['my_turn'] else 'opponent turn'}  [{tag}]")
    lines.append(f"  Opp {opp['name'] or 'P' + str(opp['seat'])}: life {opp['life']}  hand {opp['hand']}  "
                 f"library {opp['library']}  gy {len(opp['graveyard'])}")
    lines.append("    board: " + (", ".join(_fmt_perm(o) for o in opp["battlefield"]) or "-"))
    lines.append(f"  You: life {me['life']}  hand {me['hand']}  library {me['library']}  gy {len(me['graveyard'])}")
    lines.append("    board: " + (", ".join(_fmt_perm(o) for o in me["battlefield"]) or "-"))
    lines.append("    hand:  " + (", ".join(o["name"] for o in me.get("hand_cards", [])) or "-"))
    if snap.get("stack"):
        lines.append("  Stack: " + ", ".join(s["name"] for s in snap["stack"]))
    seen = snap.get("opponent_cards_seen", [])
    if seen:
        lines.append("  Opponent has shown: " + ", ".join(
            f"{s['name']}{' x' + str(s['copies']) if s['copies'] > 1 else ''}" for s in seen))
    return "\n".join(lines)


def match_review_text(match: Match, cards: Optional[CardDB], show_events: bool = False) -> str:
    opp = match.opponent
    when = ""
    if match.started_ms:
        when = datetime.fromtimestamp(match.started_ms / 1000).strftime("%Y-%m-%d %H:%M")
    result = match.outcome.upper()
    if match.result_reason and match.result_reason != "Game":
        result += f" ({match.result_reason.lower()})"
    lines = [f"=== {when} vs {opp.name if opp else '?'}  [{match.event_id or '?'}"
             f"{', ranked' if match.is_ranked else ''}]  {result}  ({match.match_id})"]
    for g in match.games:
        snap = game_snapshot(match, g, cards)
        gres = {"win": "won", "loss": "lost", "draw": "draw", "unfinished": "no result"}[g.outcome]
        if g.result_reason and g.result_reason != "Game":
            gres += f" by {g.result_reason.lower()}"
        play = ""
        if g.starting_player:
            play = " on the play" if g.starting_player == g.my_seat else " on the draw"
        lines.append(f"  Game {g.game_number}: {gres}{play}, {g.turn} turns, "
                     f"life {snap['me']['life']} to {snap['opponent']['life']}"
                     + (f", you mulliganed {snap['me']['mulligans']}x" if snap['me']['mulligans'] else ""))
        seen = snap["opponent_cards_seen"]
        if seen:
            lines.append("    Opponent showed: " + ", ".join(
                f"{s['name']}{' x' + str(s['copies']) if s['copies'] > 1 else ''} (T{s['first_turn']})"
                for s in seen))
        toks = snap["opponent_tokens_seen"]
        if toks:
            lines.append("    Opponent tokens: " + ", ".join(s["name"] for s in toks))
        mine = _seen(cards, g.my_played)
        if mine:
            lines.append("    Your cards seen: " + ", ".join(
                f"{s['name']}{' x' + str(s['copies']) if s['copies'] > 1 else ''}" for s in mine))
        if show_events:
            for e in g.events:
                if e.kind in ("draw",) and not e.name:
                    continue
                text = re.sub(rf"\bP{g.my_seat}\b", "You", e.text())
                lines.append("      " + re.sub(rf"\bP{g.opponent_seat}\b", "Opp", text))
    return "\n".join(lines)
