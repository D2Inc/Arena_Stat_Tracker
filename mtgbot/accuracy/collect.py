"""Pull what accuracy grading needs out of Arena logs.

For each of my games this records:

* the cards the opponent had shown by the end of each turn (to replay the deck guesser turn by
  turn, the way it ran live);
* every real decision Arena asked me (not "pass or tap for mana"), and what I actually did:
  the spell or land I played, keep or mulligan, which creatures attacked or blocked, targets.

The result is merged into a lifetime history like ``mtgbot-shuffle``'s, so games outlive Arena's
two-log limit.
"""

from __future__ import annotations

import glob
import json
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Optional

from .. import paths
from ..logreader.parser import OTHER_JSON, iter_log_events
from ..logreader.state import Game, Match, Tracker, _strip
from .journal import accuracy_dir


@dataclass
class DecisionRecord:
    msg_id: int
    kind: str                     # actions, attack, block, mulligan, targets, play_draw
    turn: int
    phase: str
    my_turn: bool
    options: list[str] = field(default_factory=list)   # names (or action types) on offer
    # What I did. type: Cast/Play/Activate/Pass/..., Keep/Mulligan, Attack/Block, Target, Play/Draw
    choice_type: str = ""
    choice_names: list[str] = field(default_factory=list)
    msg_ids: list[int] = field(default_factory=list)   # attack/block steps re-send the prompt

    @property
    def answered(self) -> bool:
        return bool(self.choice_type)


@dataclass
class AccuracyGame:
    match_id: str
    game_number: int
    started_ms: Optional[int]
    event_id: str
    opponent: str
    result: str                   # win, loss, draw, unfinished
    match_result: str
    on_play: Optional[bool]
    turns: int = 0
    # Cards the opponent showed in this game, by the end of each turn: {turn: {name: copies}},
    # only for turns where something new appeared.
    seen_by_turn: dict[str, dict[str, int]] = field(default_factory=dict)
    decisions: list[DecisionRecord] = field(default_factory=list)
    source_log: str = ""
    # My deck: Arena's name for it, its id, and the main deck by card name.
    my_deck_name: str = ""
    my_deck_id: str = ""
    my_deck_cards: dict[str, int] = field(default_factory=dict)
    # Filled in by grading (kept, so a game's grade doesn't change when the meta does):
    guess: dict = field(default_factory=dict)
    advice: list[dict] = field(default_factory=list)
    my_archetype: dict = field(default_factory=dict)     # closest meta deck to my list

    @property
    def ranked(self) -> bool:
        return "Ladder" in self.event_id or "Ranked" in self.event_id

    @property
    def final_seen(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for t in sorted(self.seen_by_turn, key=int):
            out.update(self.seen_by_turn[t])
        return out

    def seen_through(self, turn: int) -> dict[str, int]:
        out: dict[str, int] = {}
        for t in sorted(self.seen_by_turn, key=int):
            if int(t) <= turn:
                out.update(self.seen_by_turn[t])
        return out

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AccuracyGame":
        d = dict(d)
        d["decisions"] = [DecisionRecord(**x) for x in d.get("decisions", [])]
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


class _Notes:
    def __init__(self) -> None:
        self.decisions: list[DecisionRecord] = []
        self.by_msg: dict[int, DecisionRecord] = {}
        self.seen_by_turn: dict[str, dict[str, int]] = {}
        self.last_seen: dict[str, int] = {}
        self.combat: Optional[DecisionRecord] = None     # open attack/block decision this turn


class AccuracyTracker(Tracker):
    """The normal tracker, plus my decisions, my answers and the opponent's cards by turn."""

    def __init__(self, cards: Any = None) -> None:
        super().__init__(cards)
        self.notes: dict[int, _Notes] = {}
        # Deck picks (name, id, list) are read by the base Tracker: see Tracker.deck_for.

    def notes_for(self, g: Game) -> _Notes:
        n = self.notes.get(id(g))
        if n is None:
            n = self.notes[id(g)] = _Notes()
        return n

    def _obj_name(self, g: Game, iid: Any, grp: int = 0) -> str:
        if not grp and iid:
            o = g.objects.get(iid) or g.objects.get(g.root_id(iid))
            grp = o.grp_id if o else 0
        return self._name(grp) if grp else ""

    # ----- decisions -----
    def _decision(self, msg: dict, kind: str) -> None:
        super()._decision(msg, kind)
        g = self.current_game
        d = g.decision if g else None
        if d is None or d.kind != kind or d.msg_id != (msg.get("msgId", 0) or 0) or not d.meaningful:
            return
        n = self.notes_for(g)
        msg_id = d.msg_id
        if kind in ("attack", "block"):
            # One combat step can re-send the prompt several times; keep one record per step.
            if n.combat and n.combat.kind == kind and n.combat.turn == d.turn:
                n.combat.msg_ids.append(msg_id)
                n.by_msg[msg_id] = n.combat
                return
        opts = []
        for a in d.actions:
            name = self._obj_name(g, a.get("instance_id"), a.get("grp_id") or 0)
            opts.append(f"{a.get('type')}:{name}" if name else str(a.get("type")))
        rec = DecisionRecord(msg_id, kind, d.turn, d.phase, g.active_player == g.my_seat, opts,
                             msg_ids=[msg_id])
        n.decisions.append(rec)
        n.by_msg[msg_id] = rec
        if kind in ("attack", "block"):
            n.combat = rec
            rec.choice_type = "No attack" if kind == "attack" else "No blocks"

    def _client_message(self, payload: dict) -> None:
        g = self.current_game
        body = payload.get("payload") or {}
        if g is not None:
            n = self.notes_for(g)
            rec = n.by_msg.get(body.get("respId") or -1)
            if rec is not None:
                self._answer(g, rec, body)
        super()._client_message(payload)

    def _answer(self, g: Game, rec: DecisionRecord, body: dict) -> None:
        btype = _strip("ClientMessageType_", body.get("type"))
        if btype == "PerformActionResp":
            acts = (body.get("performActionResp") or {}).get("actions") or []
            if acts:
                a = acts[0]
                rec.choice_type = _strip("ActionType_", a.get("actionType"))
                name = self._obj_name(g, a.get("instanceId"), a.get("grpId") or 0)
                rec.choice_names = [name] if name else []
        elif btype == "MulliganResp":
            dec = (body.get("mulliganResp") or {}).get("decision", "")
            rec.choice_type = "Mulligan" if dec.endswith("Mulligan") else "Keep"
        elif btype == "SelectTargetsResp":
            t = (body.get("selectTargetsResp") or {}).get("target") or {}
            names = [self._obj_name(g, x.get("targetInstanceId")) for x in t.get("targets", []) or []]
            rec.choice_type = "Target"
            rec.choice_names = sorted(set(rec.choice_names) | {x for x in names if x})
        elif btype == "ChooseStartingPlayerResp":
            seat = (body.get("chooseStartingPlayerResp") or {}).get("systemSeatId")
            rec.choice_type = "Play" if seat == g.my_seat else "Draw"
        # attack/block: read from the creatures' combat state (see _game_state)

    # ----- game state -----
    def _game_state(self, gs: dict, ts) -> None:
        super()._game_state(gs, ts)
        g = self.current_game
        if g is None:
            return
        n = self.notes_for(g)
        c = n.combat
        if c is not None and c.turn == g.turn:
            me = g.my_seat
            if c.kind == "attack":
                names = [self._name(o.grp_id) for o in g.objects.values()
                         if o.controller == me and o.attack_state == "Attacking"]
                if names:
                    c.choice_type, c.choice_names = "Attack", sorted(names)
            else:
                names = [self._name(o.grp_id) for o in g.objects.values()
                         if o.controller == me and o.block_state == "Blocking"]
                if names:
                    c.choice_type, c.choice_names = "Block", sorted(names)
        elif c is not None and c.turn != g.turn:
            n.combat = None
        # Opponent's cards so far, keyed by the turn they had shown up by.
        now: dict[str, int] = {}
        for sc in g.opponent_seen.values():
            name = sc.name or self._name(sc.grp_id)
            now[name] = max(now.get(name, 0), sc.copies)
        if now != n.last_seen:
            changed = {k: v for k, v in now.items() if n.last_seen.get(k) != v}
            n.seen_by_turn.setdefault(str(g.turn), {}).update(changed)
            n.last_seen = now


def _opponent(m: Match) -> str:
    p = m.opponent
    return p.name if p else ""


def games_from_tracker(t: AccuracyTracker, source: str = "") -> list[AccuracyGame]:
    out: list[AccuracyGame] = []
    for m in t.matches:
        for g in m.games:
            n = t.notes.get(id(g))
            if n is None or not g.my_deck:
                continue
            pick = t.deck_for(g.my_deck, m.event_id)
            names: dict[str, int] = {}
            for gid in g.my_deck:
                nm = t._name(gid)
                names[nm] = names.get(nm, 0) + 1
            out.append(AccuracyGame(
                my_deck_name=pick["name"] if pick else "", my_deck_id=pick["id"] if pick else "",
                my_deck_cards=names,
                match_id=m.match_id, game_number=g.game_number, started_ms=m.started_ms,
                event_id=m.event_id, opponent=_opponent(m), result=g.outcome, match_result=m.outcome,
                on_play=(g.starting_player == g.my_seat) if g.starting_player else None,
                turns=g.turn, seen_by_turn=n.seen_by_turn,
                # A target prompt is re-sent once targets are picked; keep the answered one.
                decisions=[d for d in n.decisions if d.answered or d.kind != "targets"],
                source_log=os.path.basename(source)))
    return out


def default_logs() -> list[str]:
    found = sorted(glob.glob(os.path.join(paths.archive_dir(), "Player_*.log"))
                   + glob.glob(os.path.join(paths.archive_dir(), "Player_*.log.gz")),
                   key=lambda p: os.path.basename(p))
    for p in (paths.player_prev_log(), paths.player_log()):
        if os.path.exists(p):
            found.append(p)
    return found


def _fullness(r: AccuracyGame) -> tuple:
    return (r.result != "unfinished", len(r.decisions), sum(len(v) for v in r.seen_by_turn.values()))


def collect(logs: Iterable[str], cards: Any = None, progress: Callable[[str], None] = lambda s: None,
            history: Optional[list[AccuracyGame]] = None) -> list[AccuracyGame]:
    """Read every log and merge with the saved history (the fuller copy of a game wins,
    but a game already graded keeps its grade)."""
    best: dict[tuple[str, int], AccuracyGame] = {}
    for r in history or []:
        best[(r.match_id, r.game_number)] = r
    for path in logs:
        t = AccuracyTracker(cards)
        try:
            for ev in iter_log_events(path):
                t.feed(ev)
        except OSError as exc:
            progress(f"skipped {path}: {exc}")
            continue
        recs = games_from_tracker(t, path)
        progress(f"{os.path.basename(path)}: {len(recs)} game(s)")
        for r in recs:
            key = (r.match_id, r.game_number)
            old = best.get(key)
            if old is not None and not old.my_deck_cards and r.my_deck_cards:
                old.my_deck_name, old.my_deck_id, old.my_deck_cards = r.my_deck_name, r.my_deck_id, r.my_deck_cards
                old.my_archetype = {}
            if old is None:
                best[key] = r
            elif _fullness(r) > _fullness(old):
                r.guess, r.advice = old.guess, old.advice
                if old.result == "unfinished" and r.result != "unfinished":
                    r.guess = {}          # graded mid-game: grade again now it's over
                best[key] = r
    return sorted(best.values(), key=lambda r: (r.started_ms or 0, r.match_id, r.game_number))


def history_path() -> str:
    return os.path.join(accuracy_dir(), "games.json")


def save_games(recs: list[AccuracyGame], path: Optional[str] = None) -> None:
    path = path or history_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump([r.to_dict() for r in recs], fh)
    os.replace(tmp, path)


def load_games(path: Optional[str] = None) -> list[AccuracyGame]:
    path = path or history_path()
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [AccuracyGame.from_dict(d) for d in json.load(fh)]
