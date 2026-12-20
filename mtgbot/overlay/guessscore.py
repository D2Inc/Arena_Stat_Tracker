"""The deck guesser's running score for the overlay: "Bot called the deck: 7 of 9 this week".

A game counts when, by the end, the opponent showed enough cards for a sure answer (the
guesser 75%+ sure, 4+ different cards, a known meta deck). The bot "called it" when its top
guess was already that deck by the end of the opponent's 2nd turn (Arena turn 3 when they went
first, turn 4 when you did). The "locked in" turn is the opponent's turn from which the top
guess stayed right to the end.

Live games are scored by the overlay from the watcher's snapshots (watcher started with
``--guess``) and kept in ``overlay\\guesses.jsonl``. Older games come from the accuracy history
(``mtgbot-accuracy``) where it has graded them.
"""

from __future__ import annotations

import json
import os
import time
from typing import Optional

from ..guesser.guess import OTHER

SETTLED_P = 0.75
MIN_CARDS = 4
CALL_BY = 2            # the opponent's turn the guess must be right by


def cutoff_turn(i_went_first: Optional[bool]) -> int:
    """Arena turn (both players counted) at which the opponent's CALL_BY-th turn ends."""
    return 2 * CALL_BY if i_went_first is not False else 2 * CALL_BY - 1


def their_turn(arena_turn: int, i_went_first: Optional[bool]) -> int:
    """Arena turn -> which of the opponent's own turns it was (or follows)."""
    return max(1, arena_turn // 2 if i_went_first is not False else (arena_turn + 1) // 2)


def judge(timeline: list[tuple[int, str]], answer: str, i_went_first: Optional[bool]) -> tuple[bool, Optional[int]]:
    """(called by their 2nd turn, their turn it locked in) from [(arena turn, top guess)]."""
    cut = cutoff_turn(i_went_first)
    at_cut = None
    for t, name in timeline:
        if t <= cut:
            at_cut = name
    locked = None
    for t, name in reversed(timeline):
        if name != answer:
            break
        locked = t
    return at_cut == answer, (their_turn(locked, i_went_first) if locked is not None else None)


def _top(guess: Optional[dict]) -> tuple[str, float]:
    arch = (guess or {}).get("archetypes") or []
    if not arch:
        return "", 0.0
    return arch[0].get("name") or "", float(arch[0].get("probability") or 0.0)


def live_guess(snap: Optional[dict]) -> str:
    """'Azorius Control (62%)' for the game in progress, '' when the guesser is off or blind."""
    if not snap or not snap.get("in_game") or not snap.get("guesser_on"):
        return ""
    name, p = _top(snap.get("opponent_guess"))
    if not name or not (snap.get("opponent_cards_seen") or []):
        return ""
    if name == OTHER:
        return "off-meta deck?"
    return f"{name} ({round(100 * p)}%)"


class GuessScore:
    def __init__(self, path: str) -> None:
        self.path = path
        self.samples: dict[str, list[tuple[int, str]]] = {}   # match:game -> [(turn, top)]
        self.done: dict[str, dict] = {}
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                        self.done[r["key"]] = r
                    except (ValueError, KeyError):
                        continue
        except OSError:
            pass

    def feed(self, snap: Optional[dict]) -> None:
        if not snap or not snap.get("guesser_on") or not snap.get("match_id"):
            return
        key = f"{snap['match_id']}:{snap.get('game_number') or 1}"
        if key in self.done:
            return
        top, p = _top(snap.get("opponent_guess"))
        turn = int(snap.get("turn") or 0)
        if snap.get("in_game") and top:
            s = self.samples.setdefault(key, [])
            if not s or s[-1] != (turn, top):
                s.append((turn, top))
        over = snap.get("stage") == "GameOver" or (not snap.get("in_game") and snap.get("outcome"))
        if over and key in self.samples:
            cards = len({c.get("name") for c in snap.get("opponent_cards_seen") or []})
            settled = bool(top) and top != OTHER and p >= SETTLED_P and cards >= MIN_CARDS
            seat, start = (snap.get("me") or {}).get("seat"), snap.get("starting_player")
            first = (start == seat) if seat and start else None
            called, locked = judge(self.samples[key], top, first)
            rec = {"key": key, "ms": int(time.time() * 1000), "answer": top, "settled": settled,
                   "called": settled and called, "locked_their_turn": locked if settled else None,
                   "turns": turn, "rule": "their turn 2"}
            self.done[key] = rec
            self.samples.pop(key, None)
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
            except OSError:
                pass

    def score(self, period, acc_games: Optional[list] = None) -> Optional[tuple[int, int]]:
        """(called, counted) in the period, or None when nothing counts yet."""
        called = counted = 0
        seen = set()
        for r in self.done.values():
            if r.get("settled") and r.get("rule") and period.holds(r.get("ms")):
                counted += 1
                called += int(bool(r.get("called")))
                seen.add(r["key"])
        for a in acc_games or []:
            key = f"{a.match_id}:{a.game_number}"
            g = a.guess or {}
            if key in seen or not g.get("settled") or g.get("answer") in ("", OTHER) or not period.holds(a.started_ms):
                continue
            tl = [(seg["from"], seg["top"]) for seg in g.get("timeline", [])]
            ok, _ = judge(tl, g["answer"], a.on_play)
            counted += 1
            called += int(ok)
        return (called, counted) if counted else None

    def last(self) -> str:
        """'Last game: called it, locked in on their turn 2' for the newest scored live game."""
        recs = [r for r in self.done.values() if r.get("rule") and r.get("settled")]
        if not recs:
            return ""
        r = max(recs, key=lambda x: x.get("ms") or 0)
        lock = r.get("locked_their_turn")
        word = "called it" if r.get("called") else "missed"
        return f"Last game: {word}" + (f", locked in their turn {lock}" if lock else "")
