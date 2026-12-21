"""Pull shuffle-relevant facts for every game out of Arena logs.

For each of my games this records the deck list, every opening hand Arena dealt (one per
mulligan), the cards put on the bottom, every card I drew in order, play/draw, the result
and the event. A draw counts as a "fair-shuffle draw" only while the library order is
still random as far as the log can tell: scry, surveil, "look at the top" effects or
cards put into the library end that, until the next shuffle.
"""

from __future__ import annotations

import glob
import json
import os
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable, Optional

from .. import paths
from ..cards import CardDB
from ..logreader.parser import iter_log_events
from ..logreader.state import Game, Match, Tracker, _details

# Library manipulation that makes the next draws non-random until a shuffle.
_ORDERING_ANNOTATIONS = ("Scry", "Surveil", "LookAtTop", "RevealTop")
# Moves out of the library that take random cards and leave the rest random.
_RANDOM_REMOVALS = {"Mill"}


@dataclass
class Hand:
    cards: list[int]
    lands: int = -1           # -1 = unknown
    mulligan: int = 0         # 0 = first hand


@dataclass
class Draw:
    grp_id: int
    turn: int
    is_land: Optional[bool]
    fair: bool                # library order still random when drawn
    lib_size: int = 0         # library size just before this draw (if known)
    lib_lands: int = -1       # lands left in library just before this draw (-1 unknown)
    index: int = 0            # 1 = first card drawn after the keep


@dataclass
class GameRecord:
    match_id: str
    game_number: int
    started_ms: Optional[int]
    event_id: str
    best_of: int
    on_play: Optional[bool]
    result: str                       # win, loss, draw, unfinished
    match_result: str
    deck: list[int]
    deck_lands: int = -1
    hands: list[Hand] = field(default_factory=list)
    bottomed: list[int] = field(default_factory=list)
    bottomed_lands: int = 0           # -1 = unknown
    draws: list[Draw] = field(default_factory=list)
    library_log: list[list] = field(default_factory=list)   # [kind, grp, turn] in order
    notes: list[str] = field(default_factory=list)
    source_log: str = ""
    rank: str = ""                    # my constructed rank going in, e.g. "Gold 4" (ranked games)
    deck_name: str = ""               # Arena's name for my deck (from the event deck pick)
    deck_id: str = ""                 # Arena's deck id
    opponent: str = ""                # opponent's Arena name
    turns: int = 0                    # last turn number reached
    # Filled in by add_streaks():
    match_index: int = 0              # order among all my matches
    win_streak_in: int = 0            # match wins in a row just before this match
    loss_streak_in: int = 0
    game_win_streak_in: int = 0       # game wins in a row just before this game

    @property
    def mulligans(self) -> int:
        return max(0, len(self.hands) - 1)

    @property
    def kept(self) -> Optional[Hand]:
        return self.hands[-1] if self.hands else None

    @property
    def ranked(self) -> bool:
        return "Ladder" in self.event_id or "Ranked" in self.event_id

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "GameRecord":
        d = dict(d)
        d["hands"] = [Hand(**h) for h in d.get("hands", [])]
        d["draws"] = [Draw(**x) for x in d.get("draws", [])]
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})


class _GameNotes:
    """Running per-game bookkeeping while the log is replayed."""

    def __init__(self) -> None:
        self.hands: list[list[int]] = []
        self.hand_land: dict[int, bool] = {}
        self.bottomed: list[int] = []
        # Library history, in order: (kind, grp, turn). Kinds: draw, mill, remove, add,
        # order (top of library seen/arranged), shuffle.
        self.library: list[tuple[str, int, int]] = []
        self.last_mulligan_state = -1
        self.rank = ""


def rank_label(info: dict) -> str:
    """'Gold 4', 'Mythic' ... from Arena's RankGetCombinedRankInfo answer (constructed)."""
    cls = info.get("constructedClass") or ""
    if not cls or cls == "Unranked":
        return ""
    if cls == "Mythic":
        return "Mythic"
    lvl = info.get("constructedLevel")
    return f"{cls} {lvl}" if lvl else cls


class ShuffleTracker(Tracker):
    """The normal tracker, plus my opening hands, draws and library manipulation."""

    def __init__(self, cards: Optional[CardDB] = None) -> None:
        super().__init__(cards)
        self.notes: dict[int, _GameNotes] = {}
        self.land_types: dict[int, bool] = {}   # grp -> is land, learned from game objects
        self._grp_of: dict[int, int] = {}       # instance id -> last grpId seen (survives deletes)
        self.rank = ""                          # latest constructed rank Arena reported

    def feed(self, ev) -> None:
        if ev.label.startswith("RankGetCombinedRankInfo") and isinstance(ev.payload, dict):
            self.rank = rank_label(ev.payload) or self.rank
        super().feed(ev)

    def reset(self) -> None:
        super().reset()
        self.notes.clear()
        self._grp_of.clear()

    def notes_for(self, g: Game) -> _GameNotes:
        n = self.notes.get(id(g))
        if n is None:
            n = self.notes[id(g)] = _GameNotes()
        return n

    def _game_state(self, gs: dict, ts) -> None:
        if gs.get("type") == "GameStateType_Full":
            self._grp_of.clear()
        for o in gs.get("gameObjects", []) or []:
            if o.get("grpId") and o.get("instanceId"):
                self._grp_of[o["instanceId"]] = o["grpId"]
        super()._game_state(gs, ts)
        for o in gs.get("gameObjects", []) or []:
            types = o.get("cardTypes") or []
            if o.get("grpId") and types and o.get("type") == "GameObjectType_Card":
                self.land_types[o["grpId"]] = "CardType_Land" in types

    def _decision(self, msg: dict, kind: str) -> None:
        super()._decision(msg, kind)
        g = self.current_game
        if kind != "mulligan" or g is None:
            return
        seats = msg.get("systemSeatIds") or []
        if seats and g.my_seat not in seats:
            return
        n = self.notes_for(g)
        state = msg.get("gameStateId") or g.last_state_id
        if state == n.last_mulligan_state or any(k == "draw" for k, _, _ in n.library):
            return   # the same prompt sent again, or a late duplicate
        n.last_mulligan_state = state
        if not n.rank:
            n.rank = self.rank
        n.hands.append([o.grp_id for o in g.objects_in(g.my_seat, "Hand") if o.grp_id])

    def _annotation(self, g: Game, a: dict) -> None:
        super()._annotation(g, a)
        n = self.notes_for(g)
        types = [t.replace("AnnotationType_", "") for t in a.get("type", []) or []]
        det = _details(a)
        me = g.my_seat
        affected = a.get("affectedIds", []) or []

        def mine(iid) -> bool:
            if not iid:
                return False
            if iid == me:
                return True
            o = g.objects.get(iid)
            return bool(o and o.owner == me)

        touches_me = any(mine(i) for i in affected) or mine(a.get("affectorId", 0))
        if "Shuffle" in types and touches_me:
            n.library.append(("shuffle", 0, g.turn))
        if any(t in _ORDERING_ANNOTATIONS for t in types) and touches_me:
            n.library.append(("order", 0, g.turn))
        if "ZoneTransfer" not in types:
            return
        src, dst = det.get("zone_src"), det.get("zone_dest")
        category = det.get("category", "")

        def my_zone(zid, ztype) -> bool:
            z = g.zones.get(zid) if isinstance(zid, int) else None
            return bool(z and z.zone_type == ztype and z.owner == me)

        if not (my_zone(src, "Library") or my_zone(dst, "Library")):
            return
        for iid in affected:
            obj = g.objects.get(iid)
            grp = obj.grp_id if obj and obj.grp_id else (
                self._grp_of.get(iid) or self._grp_of.get(g.root_id(iid)) or 0)
            if obj is not None and obj.owner and obj.owner != me:
                continue
            draws_yet = any(k == "draw" for k, _, _ in n.library)
            if my_zone(src, "Library") and category == "Draw":
                n.library.append(("draw", grp, g.turn))
            elif my_zone(src, "Hand") and my_zone(dst, "Library") and n.hands and not draws_yet \
                    and len(n.bottomed) < len(n.hands) - 1:
                n.bottomed.append(grp)      # London mulligan: to the bottom
            elif my_zone(src, "Library"):
                n.library.append(("mill" if category in _RANDOM_REMOVALS else "remove", grp, g.turn))
            elif my_zone(dst, "Library"):
                n.library.append(("add", grp, g.turn))


def replay_library(deck: list[int], kept: list[int], bottomed: list[int],
                   history: Iterable, is_land: Callable[[int], Optional[bool]],
                   on_fair_draw: Optional[Callable[[Counter, int, int], None]] = None,
                   ) -> tuple[list[Draw], list[str]]:
    """Walk the library history and say, for each draw, what a fair shuffle offered.

    The random part of the library starts as the deck minus the seven cards dealt in the
    kept hand (cards put on the bottom sit below it until a shuffle).
    """
    notes: list[str] = []
    pool = Counter(deck)
    pool.subtract(Counter(kept))
    if any(v < 0 for v in pool.values()):
        notes.append("kept hand has cards not in the deck list; draw odds unknown")
        known = False
    else:
        known = True
    bottom = Counter(bottomed)
    random = True
    draws: list[Draw] = []

    def lands_in(c: Counter) -> int:
        total = 0
        for grp, cnt in c.items():
            if cnt <= 0:
                continue
            land = is_land(grp)
            if land is None:
                return -1
            total += cnt * land
        return total

    for kind, grp, turn in history:
        if kind == "shuffle":
            pool.update(bottom)
            bottom = Counter()
            random = True
        elif kind == "order":
            random = False
        elif kind == "add":
            pool[grp] += 1
            random = False
        elif kind in ("mill", "remove", "draw"):
            size = sum(v for v in pool.values() if v > 0)
            lib_lands = lands_in(pool) if known else -1
            if kind == "draw":
                fair = random and known and pool[grp] > 0
                if fair and on_fair_draw:
                    on_fair_draw(pool, size, grp)
                draws.append(Draw(grp, turn, is_land(grp), fair, size, lib_lands, len(draws) + 1))
            if pool[grp] > 0:
                pool[grp] -= 1
            elif bottom[grp] > 0:
                bottom[grp] -= 1
            elif known:
                known = False
                notes.append(f"card {grp} left the library but wasn't expected there; later draw odds unknown")
            if kind == "remove":
                random = False
    return draws, notes


def _best_of(m: Match) -> int:
    if "Traditional" in m.event_id or "Bo3" in m.event_id or len(m.games) > 1:
        return 3
    return 1


def records_from_tracker(t: ShuffleTracker, cards: Optional[CardDB], source: str = "") -> list[GameRecord]:
    def is_land(grp: int) -> Optional[bool]:
        if grp in t.land_types:
            return t.land_types[grp]
        c = cards.get(grp) if cards else None
        if c is not None and c.types:
            return c.is_land
        return None

    out: list[GameRecord] = []
    for m in t.matches:
        for g in m.games:
            n = t.notes.get(id(g))
            if n is None or not g.my_deck:
                continue
            rec = GameRecord(
                match_id=m.match_id, game_number=g.game_number, started_ms=m.started_ms,
                event_id=m.event_id, best_of=_best_of(m),
                on_play=(g.starting_player == g.my_seat) if g.starting_player else None,
                result=g.outcome, match_result=m.outcome, deck=list(g.my_deck),
                source_log=os.path.basename(source), turns=g.turn or 0)
            opp = m.opponent
            rec.opponent = opp.name if opp and opp.name else ""
            pick = t.deck_for(g.my_deck, m.event_id)
            if pick:
                rec.deck_name, rec.deck_id = pick["name"], pick["id"] or ""
            if rec.ranked:
                rec.rank = n.rank
            lands = [is_land(c) for c in g.my_deck]
            rec.deck_lands = -1 if None in lands else sum(bool(x) for x in lands)
            for i, h in enumerate(n.hands):
                hl = [is_land(c) for c in h]
                rec.hands.append(Hand(list(h), -1 if None in hl else sum(bool(x) for x in hl), i))
            rec.bottomed = list(n.bottomed)
            bl = [is_land(c) for c in n.bottomed]
            rec.bottomed_lands = -1 if None in bl else sum(bool(x) for x in bl)
            if rec.hands and len(n.bottomed) != rec.mulligans:
                rec.notes.append(f"{rec.mulligans} mulligan(s) but {len(n.bottomed)} card(s) seen going to the bottom")
            if rec.hands:
                kept = rec.hands[-1].cards
                if len(kept) != 7:
                    rec.notes.append(f"kept hand shows {len(kept)} cards, expected 7")
                rec.library_log = [list(x) for x in n.library]
                rec.draws, notes = replay_library(rec.deck, kept, rec.bottomed, n.library, is_land)
                rec.notes += notes
            else:
                rec.notes.append("no mulligan prompt seen; opening hand unknown")
            out.append(rec)
    return out


def default_logs() -> list[str]:
    """Archived logs (plain or packed) plus the live ones, oldest first."""
    found = sorted(glob.glob(os.path.join(paths.archive_dir(), "Player_*.log"))
                   + glob.glob(os.path.join(paths.archive_dir(), "Player_*.log.gz")),
                   key=lambda p: os.path.basename(p))
    for p in (paths.player_prev_log(), paths.player_log()):
        if os.path.exists(p):
            found.append(p)
    return found


def collect(logs: Iterable[str], cards: Optional[CardDB] = None,
            progress: Callable[[str], None] = lambda s: None,
            history: Optional[list[GameRecord]] = None) -> list[GameRecord]:
    """Read every log and merge with the saved lifetime history.

    The same game seen twice (two logs, or a log and the history) is kept once, the fuller
    copy. Games only in the history stay, so they outlive Arena's two-log limit.
    """
    recs = list(history or [])
    for path in logs:
        t = ShuffleTracker(cards)
        try:
            for ev in iter_log_events(path):
                t.feed(ev)
        except OSError as exc:
            progress(f"skipped {path}: {exc}")
            continue
        found = records_from_tracker(t, cards, path)
        progress(f"{os.path.basename(path)}: {len(found)} game(s)")
        recs = merge_records(recs, found)
    return merge_records(recs, [])


def merge_records(history: list[GameRecord], new: Iterable[GameRecord]) -> list[GameRecord]:
    """History plus new games, each game once (the fuller copy), in time order with streaks."""
    best: dict[tuple[str, int], GameRecord] = {}
    for r in history:
        best[(r.match_id, r.game_number)] = r
    for r in new:
        key = (r.match_id, r.game_number)
        old = best.get(key)
        if old is None or (len(r.draws), r.result != "unfinished") > (len(old.draws), old.result != "unfinished"):
            best[key] = r
            r, old = old, r
        # A game saved as it ended has no match result yet; take it from whichever copy does.
        if r is not None and old.match_result == "unfinished" and r.match_result != "unfinished":
            old.match_result = r.match_result
        if r is not None:
            for f in ("rank", "deck_name", "deck_id", "opponent"):
                if not getattr(old, f) and getattr(r, f):
                    setattr(old, f, getattr(r, f))
            if not old.turns and r.turns:
                old.turns = r.turns
    recs = sorted(best.values(), key=lambda r: (r.started_ms or 0, r.match_id, r.game_number))
    add_streaks(recs)
    return recs


def add_streaks(recs: list[GameRecord]) -> None:
    """Win/loss streak going into each match (and game), across all queues, in time order."""
    wins = losses = game_wins = 0
    index = 0
    last_match = None
    match_result_of: dict[str, str] = {}
    for r in recs:
        if r.match_id != last_match:
            if last_match is not None:
                res = match_result_of[last_match]
                if res == "win":
                    wins, losses = wins + 1, 0
                elif res == "loss":
                    wins, losses = 0, losses + 1
            index += 1
            last_match = r.match_id
        match_result_of[r.match_id] = r.match_result if r.match_result != "unfinished" else r.result
        r.match_index = index
        r.win_streak_in, r.loss_streak_in = wins, losses
        r.game_win_streak_in = game_wins
        if r.result == "win":
            game_wins += 1
        elif r.result == "loss":
            game_wins = 0


def save_records(recs: list[GameRecord], path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump([r.to_dict() for r in recs], fh)
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:     # Windows: someone has the file open for a moment
            if attempt == 4:
                raise
            time.sleep(0.2)


def add_log_to_history(log: str, cards: Optional[CardDB], path: str) -> int:
    """Merge one log's games into the saved history. Returns how many games were new."""
    if not os.path.exists(log):
        return 0
    history = load_records(path) if os.path.exists(path) else []
    recs = collect([log], cards, history=history)
    if recs:
        save_records(recs, path)
    return len(recs) - len(history)


def load_records(path: str) -> list[GameRecord]:
    with open(path, encoding="utf-8") as fh:
        return [GameRecord.from_dict(d) for d in json.load(fh)]


def pack_archive(recs_saved: bool, progress: Callable[[str], None] = print) -> int:
    """Gzip archived logs from older sessions (about 10x smaller). Returns bytes saved.

    Only once the history is saved, and never the sessions Arena still has as Player.log
    or Player-prev.log (those may still be growing).
    """
    import gzip
    import shutil
    from ..logreader.archive import session_stamp
    if not recs_saved:
        return 0
    live = {session_stamp(p) for p in (paths.player_log(), paths.player_prev_log()) if os.path.exists(p)}
    saved = 0
    for path in sorted(glob.glob(os.path.join(paths.archive_dir(), "Player_*.log"))):
        stamp = os.path.basename(path)[len("Player_"):-len(".log")]
        if stamp in live:
            continue
        gz = path + ".gz"
        tmp = gz + ".part"
        before = os.path.getsize(path)
        with open(path, "rb") as src, gzip.open(tmp, "wb", compresslevel=6) as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        os.replace(tmp, gz)
        os.remove(path)
        saved += before - os.path.getsize(gz)
        progress(f"packed {os.path.basename(path)}: {before // 2**20} MB -> {os.path.getsize(gz) // 2**20} MB")
    return saved


def records_path() -> str:
    return os.path.join(paths.data_dir(), "shuffle", "games.json")
