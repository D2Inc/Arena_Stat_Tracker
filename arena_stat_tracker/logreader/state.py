"""Rebuild matches and games from parsed Player.log events.

Arena's game engine (the GRE) sends ``GameStateMessage`` objects: one full state at the
start of a game, then diffs. Each diff replaces whole game objects, zones and players
that changed, lists deleted instance ids, and carries annotations that describe what
happened (a land was played, a spell was cast, life changed, ...). ``Tracker`` applies
them in order and keeps a readable picture of the game plus an event history.

Only information Arena shows to this player is used: the opponent's hand and library
stay hidden unless Arena reveals the cards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time as _time
from typing import Any, Callable, Optional

from ..cards import CardDB
from .parser import CLIENT_TO_GRE, GRE_TO_CLIENT, MATCH_ROOM, OTHER_JSON, LogEvent

PUBLIC_ZONES = {"Battlefield", "Graveyard", "Exile", "Stack", "Revealed", "Command"}
CARD_OBJECT_TYPES = {"GameObjectType_Card", "GameObjectType_Adventure", "GameObjectType_Omen",
                     "GameObjectType_MDFCBack", "GameObjectType_SplitCard"}
# Event ids for ranked Constructed queues contain "Ladder" (e.g. "Ladder", "Traditional_Ladder").
RANKED_MARKERS = ("Ladder", "Ranked")


def _best_of(win_condition: str) -> int:
    """MatchWinCondition_SingleElimination -> 1, MatchWinCondition_Best2of3 -> 3; 0 if unknown."""
    if win_condition.endswith("SingleElimination"):
        return 1
    m = re.search(r"of(\d+)$", win_condition, re.I)
    return int(m.group(1)) if m else 0


def _strip(prefix: str, value: Optional[str]) -> str:
    if not value:
        return ""
    return value[len(prefix):] if value.startswith(prefix) else value


def _details(annotation: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for d in annotation.get("details", []) or []:
        for key in ("valueInt32", "valueString", "valueUint32", "valueBool", "valueInt64"):
            if key in d:
                vals = d[key]
                out[d.get("key", "")] = vals[0] if len(vals) == 1 else vals
                break
    return out


@dataclass
class GameObject:
    instance_id: int
    grp_id: int
    obj_type: str
    zone_id: int
    owner: int
    controller: int
    visibility: str = ""
    card_types: list[str] = field(default_factory=list)
    subtypes: list[str] = field(default_factory=list)
    power: Optional[int] = None
    toughness: Optional[int] = None
    tapped: bool = False
    attached_to: Optional[int] = None
    counters: dict[str, int] = field(default_factory=dict)
    is_token: bool = False
    has_summoning_sickness: bool = False
    attack_state: str = ""     # Declared, Attacking (empty when not attacking)
    block_state: str = ""      # Declared, Blocking, Blocked, Unblocked

    @classmethod
    def from_msg(cls, o: dict) -> "GameObject":
        counters = {}
        for c in o.get("counters", []) or []:
            counters[_strip("CounterType_", c.get("type"))] = c.get("count", 0)
        return cls(
            instance_id=o["instanceId"],
            grp_id=o.get("grpId", 0),
            obj_type=o.get("type", ""),
            zone_id=o.get("zoneId", 0),
            owner=o.get("ownerSeatId", 0),
            controller=o.get("controllerSeatId", o.get("ownerSeatId", 0)),
            visibility=_strip("Visibility_", o.get("visibility")),
            card_types=[_strip("CardType_", t) for t in o.get("cardTypes", []) or []],
            subtypes=[_strip("SubType_", t) for t in o.get("subtypes", []) or []],
            power=(o.get("power") or {}).get("value"),
            toughness=(o.get("toughness") or {}).get("value"),
            tapped=bool(o.get("isTapped")),
            attached_to=o.get("attachedToId"),
            counters=counters,
            is_token=o.get("type") == "GameObjectType_Token",
            has_summoning_sickness=bool(o.get("hasSummoningSickness")),
            attack_state=_strip("AttackState_", o.get("attackState")),
            block_state=_strip("BlockState_", o.get("blockState")),
        )


@dataclass
class Zone:
    zone_id: int
    zone_type: str
    owner: int
    object_ids: list[int] = field(default_factory=list)
    visibility: str = ""


@dataclass
class PlayerState:
    seat: int
    team: int = 0
    name: str = ""
    user_id: str = ""
    life: int = 20
    starting_life: int = 20
    mulligans: int = 0


@dataclass
class GameEvent:
    turn: int
    phase: str
    seat: int            # player the event is about (controller/owner, or the player hit)
    kind: str            # land, cast, resolve, draw, dies, exile, discard, life, damage, ...
    grp_id: int = 0
    name: str = ""
    amount: int = 0
    detail: str = ""

    def text(self) -> str:
        who = f"P{self.seat}"
        if self.kind == "life":
            return f"T{self.turn} {who} life {self.amount:+d}"
        if self.kind == "damage":
            return f"T{self.turn} {self.name or 'damage'} deals {self.amount} to {self.detail}"
        if self.kind == "turn":
            return f"T{self.turn} begins ({who} active)"
        extra = f" ({self.detail})" if self.detail else ""
        return f"T{self.turn} {who} {self.kind} {self.name}{extra}".rstrip()


@dataclass
class SeenCard:
    grp_id: int
    name: str
    first_turn: int
    instances: set[int] = field(default_factory=set)   # distinct physical cards
    zones: set[str] = field(default_factory=set)
    revealed_only: bool = True

    @property
    def copies(self) -> int:
        return max(1, len(self.instances))


# Prompts Arena sends when it waits for this player. Value: short kind name.
DECISION_REQS = {
    "GREMessageType_ActionsAvailableReq": "actions",
    "GREMessageType_DeclareAttackersReq": "attack",
    "GREMessageType_DeclareBlockersReq": "block",
    "GREMessageType_MulliganReq": "mulligan",
    "GREMessageType_SelectTargetsReq": "targets",
    "GREMessageType_ChooseStartingPlayerReq": "play_draw",
}
# Actions that don't need advice by themselves (passing, tapping for mana).
TRIVIAL_ACTIONS = {"Pass", "Activate_Mana", "FloatMana", "Concede"}


@dataclass
class Decision:
    """Arena is waiting for this player to choose something."""
    kind: str                 # see DECISION_REQS values
    state_id: int             # game state the prompt belongs to
    turn: int
    phase: str
    msg_id: int = 0
    actions: list[dict] = field(default_factory=list)   # {"type", "grp_id", "instance_id", ...}
    created: float = 0.0      # time.monotonic() when it arrived

    @property
    def meaningful(self) -> bool:
        """Worth advice: a real choice, not just "pass priority" or "tap for mana"."""
        if self.kind != "actions":
            return True
        return any(a.get("type") not in TRIVIAL_ACTIONS for a in self.actions)


def _decision_actions(kind: str, body: dict) -> list[dict]:
    out: list[dict] = []
    if kind == "actions":
        for a in body.get("actions", []) or []:
            d = {"type": _strip("ActionType_", a.get("actionType"))}
            if a.get("grpId"):
                d["grp_id"] = a["grpId"]
            if a.get("instanceId"):
                d["instance_id"] = a["instanceId"]
            if a.get("abilityGrpId"):
                d["ability_grp_id"] = a["abilityGrpId"]
            out.append(d)
    elif kind == "attack":
        for a in body.get("attackers", []) or body.get("qualifiedAttackers", []) or []:
            out.append({"type": "Attacker", "instance_id": a.get("attackerInstanceId")})
    elif kind == "block":
        for b in body.get("blockers", []) or []:
            out.append({"type": "Blocker", "instance_id": b.get("blockerInstanceId"),
                        "can_block": list(b.get("attackerInstanceIds", []) or [])})
    elif kind == "targets":
        for t in body.get("targets", []) or []:
            for tt in t.get("targets", []) or []:
                if tt.get("targetInstanceId"):
                    out.append({"type": "Target", "instance_id": tt["targetInstanceId"]})
    return out


class Game:
    def __init__(self, match_id: str, game_number: int, my_seat: int) -> None:
        self.match_id = match_id
        self.game_number = game_number
        self.my_seat = my_seat
        self.players: dict[int, PlayerState] = {}
        self.objects: dict[int, GameObject] = {}
        self.zones: dict[int, Zone] = {}
        self.turn_info: dict[str, Any] = {}
        self.stage = ""
        self.winning_team: Optional[int] = None
        self.result_type = ""      # WinLoss, Draw
        self.result_reason = ""    # Game, Concede, Timeout, Force, ...
        self.events: list[GameEvent] = []
        self.opponent_seen: dict[int, SeenCard] = {}
        self.opponent_tokens: dict[int, SeenCard] = {}
        self.my_played: dict[int, SeenCard] = {}
        self.my_deck: list[int] = []
        self.my_sideboard: list[int] = []
        self.starting_player: Optional[int] = None
        self.last_state_id = 0
        self.decision: Optional[Decision] = None
        self._root: dict[int, int] = {}   # instance id -> first instance id of that card

    # ----- helpers -----
    @property
    def opponent_seat(self) -> int:
        others = [s for s in self.players if s != self.my_seat]
        return others[0] if others else (2 if self.my_seat == 1 else 1)

    @property
    def turn(self) -> int:
        return int(self.turn_info.get("turnNumber", 0) or 0)

    @property
    def phase(self) -> str:
        p = _strip("Phase_", self.turn_info.get("phase"))
        s = _strip("Step_", self.turn_info.get("step"))
        return f"{p}/{s}" if s else p

    @property
    def active_player(self) -> int:
        return int(self.turn_info.get("activePlayer", 0) or 0)

    @property
    def over(self) -> bool:
        return self.stage == "GameOver"

    @property
    def won(self) -> Optional[bool]:
        if self.winning_team is None:
            return None
        me = self.players.get(self.my_seat)
        team = me.team if me and me.team else self.my_seat
        return self.winning_team == team

    @property
    def outcome(self) -> str:
        return _outcome(self.won, self.result_type)

    def zone_type(self, zone_id: int) -> str:
        z = self.zones.get(zone_id)
        return z.zone_type if z else ""

    def zone_of(self, seat: int, zone_type: str) -> Optional[Zone]:
        for z in self.zones.values():
            if z.owner == seat and z.zone_type == zone_type:
                return z
        return None

    def zone_size(self, seat: int, zone_type: str) -> int:
        z = self.zone_of(seat, zone_type)
        return len(z.object_ids) if z else 0

    def battlefield(self, seat: Optional[int] = None) -> list[GameObject]:
        out = []
        for z in self.zones.values():
            if z.zone_type != "Battlefield":
                continue
            for oid in z.object_ids:
                o = self.objects.get(oid)
                if o and (seat is None or o.controller == seat):
                    out.append(o)
        return out

    def objects_in(self, seat: int, zone_type: str) -> list[GameObject]:
        z = self.zone_of(seat, zone_type)
        if not z:
            # Shared zones (stack, exile, battlefield) have no owner; filter by owner.
            out = []
            for zz in self.zones.values():
                if zz.zone_type == zone_type and not zz.owner:
                    out += [self.objects[i] for i in zz.object_ids
                            if i in self.objects and self.objects[i].owner == seat]
            return out
        return [self.objects[i] for i in z.object_ids if i in self.objects]

    def root_id(self, instance_id: int) -> int:
        seen = set()
        while instance_id in self._root and instance_id not in seen:
            seen.add(instance_id)
            instance_id = self._root[instance_id]
        return instance_id


class Match:
    def __init__(self, match_id: str) -> None:
        self.match_id = match_id
        self.event_id = ""
        self.players: dict[int, PlayerState] = {}
        self.my_seat = 0
        self.games: list[Game] = []
        self.winning_team: Optional[int] = None
        self.result_type = ""
        self.result_reason = ""
        self.completed = False
        self.started_ms: Optional[int] = None
        self.best_of = 0            # from Arena's match rules; 0 = not seen

    @property
    def is_ranked(self) -> bool:
        return any(m in self.event_id for m in RANKED_MARKERS)

    @property
    def opponent(self) -> Optional[PlayerState]:
        for seat, p in self.players.items():
            if seat != self.my_seat:
                return p
        return None

    @property
    def current_game(self) -> Optional[Game]:
        return self.games[-1] if self.games else None

    @property
    def won(self) -> Optional[bool]:
        if self.winning_team is None:
            return None
        me = self.players.get(self.my_seat)
        return self.winning_team == (me.team if me and me.team else self.my_seat)

    @property
    def outcome(self) -> str:
        return _outcome(self.won, self.result_type)


def _outcome(won: Optional[bool], result_type: str) -> str:
    if result_type == "Draw":
        return "draw"
    return {True: "win", False: "loss", None: "unfinished"}[won]


def _apply_result(obj: Any, r: dict) -> None:
    obj.result_type = _strip("ResultType_", r.get("result")) or obj.result_type
    obj.result_reason = _strip("ResultReason_", r.get("reason")) or obj.result_reason
    if r.get("winningTeamId"):
        obj.winning_team = r["winningTeamId"]


Listener = Callable[[str, "Tracker"], None]


class Tracker:
    """Feed it ``LogEvent``s; it keeps ``matches`` up to date and calls listeners.

    Listener notifications: ``match_start``, ``game_start``, ``state`` (after each applied
    game state), ``turn``, ``game_over``, ``match_over``, ``decision`` (Arena is waiting for
    this player) and ``decision_done`` (they answered, or the game moved on).
    """

    def __init__(self, cards: Optional[CardDB] = None) -> None:
        self.cards = cards
        self.matches: list[Match] = []
        self._by_id: dict[str, Match] = {}
        self.install_dir: Optional[str] = None
        self.detailed_logs: Optional[bool] = None
        self.listeners: list[Listener] = []
        self._pending_deck: Optional[tuple[list[int], list[int]]] = None
        self._my_seat_hint = 0
        self.deck_name = ""            # Arena's name for the deck last picked for an event
        # Every deck picked for an event (EventSetDeckV3): name, id, event and main deck.
        self.deck_picks: list[dict] = []

    def reset(self) -> None:
        """Forget everything (Arena restarted and started a new log)."""
        self.matches.clear()
        self._by_id.clear()
        self._pending_deck = None
        self._my_seat_hint = 0
        self.detailed_logs = None

    # ----- plumbing -----
    def on(self, listener: Listener) -> None:
        self.listeners.append(listener)

    def _emit(self, what: str) -> None:
        for fn in self.listeners:
            fn(what, self)

    def _name(self, grp_id: int) -> str:
        if not grp_id:
            return ""
        return self.cards.name(grp_id) if self.cards else f"#{grp_id}"

    @property
    def current_match(self) -> Optional[Match]:
        return self.matches[-1] if self.matches else None

    @property
    def current_game(self) -> Optional[Game]:
        m = self.current_match
        return m.current_game if m else None

    def _match(self, match_id: str) -> Match:
        m = self._by_id.get(match_id)
        if m is None:
            m = Match(match_id)
            self._by_id[match_id] = m
            self.matches.append(m)
            self._emit("match_start")
        return m

    # ----- entry point -----
    def feed(self, ev: LogEvent) -> None:
        if ev.kind == GRE_TO_CLIENT:
            for msg in ev.payload["greToClientEvent"].get("greToClientMessages", []):
                self._gre_message(msg, ev.payload.get("timestamp"))
        elif ev.kind == MATCH_ROOM:
            self._match_room(ev.payload["matchGameRoomStateChangedEvent"])
        elif ev.kind == CLIENT_TO_GRE:
            self._client_message(ev.payload)
        elif ev.kind == "install_dir":
            self.install_dir = ev.payload
        elif ev.kind == "detailed_logs":
            self.detailed_logs = ev.payload.upper().startswith("ENABLED")
        elif ev.kind == OTHER_JSON and ev.label.startswith("EventSetDeck") and isinstance(ev.payload, dict):
            self._deck_pick_name(ev.payload)

    def _deck_pick_name(self, payload: dict) -> None:
        req = payload.get("request")
        if isinstance(req, str):
            try:
                import json
                req = json.loads(req)
            except ValueError:
                return
        if not isinstance(req, dict):
            return
        summ = req.get("Summary") or {}
        name = summ.get("Name")
        if name:
            self.deck_name = str(name)
        from collections import Counter
        main: Counter = Counter()
        for c in ((req.get("Deck") or {}).get("MainDeck") or []):
            if isinstance(c, dict) and c.get("cardId"):
                main[c["cardId"]] += int(c.get("quantity") or 0)
        if name and main:
            self.deck_picks.append({"event": req.get("EventName", ""), "name": str(name),
                                    "id": summ.get("DeckId", ""), "main": main})

    def deck_for(self, my_deck: list[int], event_id: str) -> Optional[dict]:
        """The picked deck this game used: an exact list match, else the closest (sideboarded
        games differ by a few cards), else the last deck picked for the same event."""
        if not self.deck_picks or not my_deck:
            return None
        from collections import Counter
        mine = Counter(my_deck)
        best, best_overlap = None, 0.0
        for d in reversed(self.deck_picks):
            if d["main"] == mine:
                return d
            overlap = sum((d["main"] & mine).values()) / max(sum(mine.values()), 1)
            if overlap > best_overlap:
                best, best_overlap = d, overlap
        if best_overlap >= 0.8:
            return best
        same_event = [d for d in self.deck_picks if d["event"] == event_id]
        return same_event[-1] if same_event and best_overlap >= 0.5 else None

    # ----- match room -----
    def _match_room(self, evt: dict) -> None:
        info = evt.get("gameRoomInfo", {})
        cfg = info.get("gameRoomConfig", {})
        match_id = cfg.get("matchId") or (info.get("finalMatchResult") or {}).get("matchId")
        if not match_id:
            return
        m = self._match(match_id)
        for p in cfg.get("reservedPlayers", []) or []:
            seat = p.get("systemSeatId", 0)
            ps = m.players.setdefault(seat, PlayerState(seat))
            ps.name = p.get("playerName", ps.name)
            ps.user_id = p.get("userId", ps.user_id)
            ps.team = p.get("teamId", ps.team)
            m.event_id = p.get("eventId", m.event_id) or m.event_id
        final = info.get("finalMatchResult")
        if final:
            for r in final.get("resultList", []):
                if r.get("scope") == "MatchScope_Match":
                    _apply_result(m, r)
            if not m.completed:
                m.completed = True
                self._emit("match_over")

    # ----- client messages (mulligans, sideboarding) -----
    def _client_message(self, payload: dict) -> None:
        body = payload.get("payload") or {}
        g = self.current_game
        btype = body.get("type", "")
        if g and g.decision and (btype.endswith("Resp") or btype.startswith("ClientMessageType_Submit")):
            g.decision = None
            self._emit("decision_done")
        if body.get("type") == "ClientMessageType_MulliganResp" and g:
            if (body.get("mulliganResp") or {}).get("decision") == "MulliganOption_Mulligan":
                me = g.players.get(g.my_seat)
                if me:
                    me.mulligans += 1

    # ----- GRE messages -----
    def _gre_message(self, msg: dict, ts: Any) -> None:
        mtype = msg.get("type", "")
        seats = msg.get("systemSeatIds") or []
        if seats:
            self._my_seat_hint = seats[0]
        if mtype == "GREMessageType_ConnectResp":
            deck = (msg.get("connectResp") or {}).get("deckMessage") or {}
            self._pending_deck = (deck.get("deckCards", []) or [], deck.get("sideboardCards", []) or [])
        elif mtype == "GREMessageType_SubmitDeckReq":
            deck = (msg.get("submitDeckReq") or {}).get("deck") or {}
            if deck.get("deckCards"):
                self._pending_deck = (deck.get("deckCards", []), deck.get("sideboardCards", []) or [])
        elif mtype in ("GREMessageType_GameStateMessage", "GREMessageType_QueuedGameStateMessage"):
            gs = msg.get("gameStateMessage")
            if gs:
                self._game_state(gs, ts)
        elif mtype in DECISION_REQS:
            self._decision(msg, DECISION_REQS[mtype])
        elif mtype == "GREMessageType_IntermissionReq":
            res = (msg.get("intermissionReq") or {}).get("result") or {}
            g = self.current_game
            m = self.current_match
            if res.get("scope") == "MatchScope_Match" and m:
                _apply_result(m, res)
            if g and g.winning_team is None and res.get("winningTeamId"):
                _apply_result(g, res)

    def _decision(self, msg: dict, kind: str) -> None:
        g, m = self.current_game, self.current_match
        if g is None or m is None:
            return
        seats = msg.get("systemSeatIds") or []
        if seats and m.my_seat and m.my_seat not in seats:
            return
        key = {"actions": "actionsAvailableReq", "attack": "declareAttackersReq",
               "block": "declareBlockersReq", "mulligan": "mulliganReq",
               "targets": "selectTargetsReq", "play_draw": "chooseStartingPlayerReq"}[kind]
        body = msg.get(key) or {}
        g.decision = Decision(kind, msg.get("gameStateId") or g.last_state_id, g.turn, g.phase,
                              msg.get("msgId", 0) or 0, _decision_actions(kind, body), _time.monotonic())
        self._emit("decision")

    def _game_for(self, gs: dict, ts: Any) -> Optional[Game]:
        info = gs.get("gameInfo") or {}
        match_id = info.get("matchID")
        number = info.get("gameNumber")
        m = self._match(match_id) if match_id else self.current_match
        if m is None:
            return None
        if not m.my_seat and self._my_seat_hint:
            m.my_seat = self._my_seat_hint
        g = m.current_game
        new_game = g is None or (number is not None and number != g.game_number) or (
            gs.get("type") == "GameStateType_Full" and g.over)
        if new_game:
            if ts and m.started_ms is None:
                try:
                    m.started_ms = int(ts)
                except (TypeError, ValueError):
                    pass
            g = Game(m.match_id, number or (len(m.games) + 1), m.my_seat or self._my_seat_hint or 1)
            for seat, p in m.players.items():
                g.players[seat] = PlayerState(seat, p.team, p.name, p.user_id)
            if self._pending_deck:
                g.my_deck, g.my_sideboard = self._pending_deck
            m.games.append(g)
            self._emit("game_start")
        return g

    def _game_state(self, gs: dict, ts: Any) -> None:
        g = self._game_for(gs, ts)
        if g is None:
            return
        state_id = gs.get("gameStateId", 0) or 0
        if state_id and state_id <= g.last_state_id and gs.get("type") != "GameStateType_Full":
            return  # already applied (queued messages are re-sent)
        if state_id:
            g.last_state_id = state_id
        if g.decision and state_id and state_id > g.decision.state_id:
            g.decision = None
            self._emit("decision_done")

        if gs.get("type") == "GameStateType_Full":
            g.objects.clear()
            g.zones.clear()

        info = gs.get("gameInfo")
        if info:
            m = self._by_id.get(g.match_id)
            if m and info.get("matchWinCondition"):
                m.best_of = _best_of(info["matchWinCondition"]) or m.best_of
            g.stage = _strip("GameStage_", info.get("stage")) or g.stage
            for r in info.get("results", []) or []:
                if r.get("scope") == "MatchScope_Game":
                    _apply_result(g, r)
                elif r.get("scope") == "MatchScope_Match":
                    m = self._by_id.get(g.match_id)
                    if m:
                        _apply_result(m, r)

        for p in gs.get("players", []) or []:
            seat = p.get("systemSeatNumber") or p.get("controllerSeatId")
            if not seat:
                continue
            ps = g.players.setdefault(seat, PlayerState(seat))
            ps.team = p.get("teamId", ps.team)
            if "lifeTotal" in p:
                ps.life = p["lifeTotal"]
            ps.starting_life = p.get("startingLifeTotal", ps.starting_life)

        for z in gs.get("zones", []) or []:
            g.zones[z["zoneId"]] = Zone(z["zoneId"], _strip("ZoneType_", z.get("type")),
                                        z.get("ownerSeatId", 0), list(z.get("objectInstanceIds", []) or []),
                                        _strip("Visibility_", z.get("visibility")))

        for o in gs.get("gameObjects", []) or []:
            obj = GameObject.from_msg(o)
            g.objects[obj.instance_id] = obj
            self._note_seen(g, obj)

        for iid in gs.get("diffDeletedInstanceIds", []) or []:
            g.objects.pop(iid, None)

        old_turn = g.turn
        if gs.get("turnInfo"):
            ti = gs["turnInfo"]
            if "phase" in ti and "step" not in ti:
                g.turn_info.pop("step", None)   # main phases have no step
            g.turn_info.update(ti)
            if g.starting_player is None and g.turn == 1 and g.active_player:
                g.starting_player = g.active_player

        for a in gs.get("annotations", []) or []:
            self._annotation(g, a)

        if g.turn != old_turn and g.turn:
            self._emit("turn")
        self._emit("state")
        if g.over and not getattr(g, "_over_emitted", False):
            g._over_emitted = True  # type: ignore[attr-defined]
            self._emit("game_over")

    def _note_seen(self, g: Game, obj: GameObject) -> None:
        """Record cards the opponent has shown, and cards I've put into play."""
        if not obj.grp_id:
            return
        zt = g.zone_type(obj.zone_id)
        is_card = obj.obj_type in CARD_OBJECT_TYPES
        is_reveal = obj.obj_type == "GameObjectType_RevealedCard" or zt == "Revealed"
        if not (is_card or is_reveal or obj.is_token):
            return
        if not (zt in PUBLIC_ZONES or is_reveal or obj.visibility in ("Public", "Revealed")):
            return
        if obj.owner == g.my_seat:
            if obj.is_token or zt not in PUBLIC_ZONES:
                return
            book = g.my_played
        else:
            book = g.opponent_tokens if obj.is_token else g.opponent_seen
        sc = book.get(obj.grp_id)
        if sc is None:
            sc = SeenCard(obj.grp_id, self._name(obj.grp_id), g.turn)
            book[obj.grp_id] = sc
        if zt:
            sc.zones.add(zt)
        if is_card or obj.is_token:
            sc.instances.add(g.root_id(obj.instance_id))
            sc.revealed_only = False

    def _annotation(self, g: Game, a: dict) -> None:
        types = a.get("type", []) or []
        det = _details(a)
        affected = a.get("affectedIds", []) or []
        turn, phase = g.turn, g.phase

        if "AnnotationType_ObjectIdChanged" in types:
            orig, new = det.get("orig_id"), det.get("new_id")
            if isinstance(orig, int) and isinstance(new, int):
                g._root[new] = orig
                # Re-key anything already recorded under the new id.
                for book in (g.opponent_seen, g.opponent_tokens, g.my_played):
                    for sc in book.values():
                        if new in sc.instances:
                            sc.instances.discard(new)
                            sc.instances.add(g.root_id(new))

        if "AnnotationType_ZoneTransfer" in types:
            category = det.get("category", "")
            for iid in affected:
                obj = g.objects.get(iid)
                if obj is None:
                    continue
                kind = {
                    "PlayLand": "land", "CastSpell": "cast", "Resolve": "resolve",
                    "Draw": "draw", "Discard": "discard", "Exile": "exile", "Mill": "mill",
                    "Destroy": "dies", "Sacrifice": "sacrifice", "Countered": "countered",
                    "Return": "return", "Put": "put", "Warp": "cast",
                }.get(category)
                if kind is None and category.startswith("SBA_"):
                    kind = "dies"
                if kind is None:
                    kind = category.lower() or "move"
                if kind == "draw" and obj.owner != g.my_seat:
                    name, grp = "", 0     # opponent's draws are hidden
                else:
                    name, grp = self._name(obj.grp_id), obj.grp_id
                src = g.zone_type(det.get("zone_src", 0)) if isinstance(det.get("zone_src"), int) else ""
                dst = g.zone_type(det.get("zone_dest", 0)) if isinstance(det.get("zone_dest"), int) else ""
                detail = f"{src}->{dst}" if kind in ("move", "put", "return", "exile") and src and dst else ""
                if category.startswith("SBA_"):
                    detail = category[4:]
                g.events.append(GameEvent(turn, phase, obj.controller or obj.owner, kind, grp, name,
                                          detail=detail))

        if "AnnotationType_ModifiedLife" in types:
            delta = det.get("life", 0)
            for seat in affected:
                if seat in g.players and isinstance(delta, int):
                    g.events.append(GameEvent(turn, phase, seat, "life", amount=delta))

        if "AnnotationType_DamageDealt" in types:
            src = g.objects.get(a.get("affectorId", 0))
            dmg = det.get("damage", 0)
            for target in affected:
                if target in g.players:
                    tname = f"P{target}"
                else:
                    t = g.objects.get(target)
                    tname = self._name(t.grp_id) if t else f"#{target}"
                g.events.append(GameEvent(turn, phase, src.controller if src else 0, "damage",
                                          src.grp_id if src else 0,
                                          self._name(src.grp_id) if src else "",
                                          amount=dmg if isinstance(dmg, int) else 0, detail=tname))

        if "AnnotationType_NewTurnStarted" in types:
            if turn:
                g.events.append(GameEvent(turn, phase, g.active_player, "turn"))

        if "AnnotationType_TokenCreated" in types:
            for iid in affected:
                obj = g.objects.get(iid)
                if obj:
                    g.events.append(GameEvent(turn, phase, obj.controller, "token",
                                              obj.grp_id, self._name(obj.grp_id)))
