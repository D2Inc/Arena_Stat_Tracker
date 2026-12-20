"""Grade the deck guesser and the play advisor against what actually happened.

Neither has a perfect answer key, so the definitions are spelled out here and in
docs/accuracy.md:

Deck guess. Arena never shows the opponent's full list. The answer for a match is what the
guesser concludes from *every* card the opponent showed across all games of the match (or a
label you gave with ``mtgbot-accuracy label``). It only counts when that final call is clear
(at least ``SETTLED_P`` sure and at least ``MIN_CARDS`` different cards seen); otherwise the
game is "unclear" and left out of the percentages. A guess at turn N is right when its top
pick matches the answer.

Advice. "Followed" means you made the play the advisor suggested (same card, same attackers,
keep vs mulligan...). Advice counts as correct when you followed it, or when you didn't and an
after-game review with the local model thinking hard (``--review``) judged the suggestion at
least as good as your play. Advice that showed up after you had already acted is "late" and
left out.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from ..guesser.guess import OTHER, Guesser
from ..guesser.meta import norm
from .collect import AccuracyGame, DecisionRecord

SETTLED_P = 0.75
MIN_CARDS = 4
CHECK_TURNS = (2, 3, 4, 5, 6, 8, 10)


# ---------------------------------------------------------------- deck guess
def _merge(into: dict[str, int], more: dict[str, int]) -> dict[str, int]:
    out = dict(into)
    for k, v in more.items():
        out[k] = max(out.get(k, 0), v)
    return out


def _as_seen(d: dict[str, int]) -> list[dict]:
    return [{"name": k, "copies": v} for k, v in d.items()]


def _top(guesser: Guesser, seen: dict[str, int], game_number: int) -> tuple[str, float, list[str]]:
    """Top pick, its probability, and the top three (off-meta included as a pick)."""
    g = guesser.guess(_as_seen(seen), game_number=game_number)
    picks = [(r.name, r.probability) for r in g.ranking[:3]] + [(OTHER, g.other)]
    picks.sort(key=lambda x: -x[1])
    return picks[0][0], picks[0][1], [n for n, _ in picks[:3]]


def grade_guesses(games: list[AccuracyGame], guesser: Guesser, labels: Optional[dict[str, str]] = None,
                  regrade: bool = False) -> int:
    """Fill ``game.guess`` for games not graded yet. Returns how many were graded."""
    labels = labels or {}
    by_match: dict[str, list[AccuracyGame]] = {}
    for r in games:
        by_match.setdefault(r.match_id, []).append(r)
    done = 0
    for mid, gs in by_match.items():
        gs.sort(key=lambda r: r.game_number)
        all_seen: dict[str, int] = {}
        for r in gs:
            all_seen = _merge(all_seen, r.final_seen)
        last_game = gs[-1].game_number
        label = labels.get(mid)
        answer, answer_p, _ = _top(guesser, all_seen, last_game) if all_seen else ("", 0.0, [])
        distinct = len(all_seen)
        prior: dict[str, int] = {}
        for r in gs:
            labelled_now = bool(label) and r.guess.get("answer_source") != "label"
            if r.guess and not regrade and not labelled_now and r.result != "unfinished":
                prior = _merge(prior, r.final_seen)
                continue
            truth = label or answer
            settled = bool(label) or (answer_p >= SETTLED_P and distinct >= MIN_CARDS)
            timeline = []
            last = None
            for t in range(1, max(r.turns, 1) + 1):
                seen = _merge(prior, r.seen_through(t))
                if not seen:
                    continue
                key = tuple(sorted(seen.items()))
                if key == last:
                    timeline[-1]["to"] = t
                    continue
                last = key
                name, p, top3 = _top(guesser, seen, r.game_number)
                timeline.append({"from": t, "to": t, "top": name, "p": round(p, 3), "top3": top3,
                                 "cards": len(seen)})
            r.guess = {
                "answer": truth, "answer_source": "label" if label else "all cards seen",
                "answer_p": 1.0 if label else round(answer_p, 3), "cards_seen": distinct,
                "settled": settled, "timeline": timeline, "meta": guesser.meta.source,
                "meta_fetched": guesser.meta.fetched_at,
            }
            r.guess.update(_guess_scores(r.guess, r.turns))
            prior = _merge(prior, r.final_seen)
            done += 1
    return done


def seg_at(guess: dict, turn: int) -> Optional[dict]:
    """The guesser's state at the end of ``turn`` (None before any card was seen)."""
    found = None
    for seg in guess.get("timeline", []):
        if seg["from"] <= turn:
            found = seg
    return found


def top_at(guess: dict, turn: int) -> Optional[str]:
    seg = seg_at(guess, turn)
    return seg["top"] if seg else None


def _guess_scores(guess: dict, turns: int) -> dict:
    ans = guess["answer"]
    tl = guess.get("timeline", [])
    right_at, top3_at = {}, {}
    for t in CHECK_TURNS:
        if t > turns:
            continue
        seg = seg_at(guess, t)
        right_at[str(t)] = None if seg is None else seg["top"] == ans
        top3_at[str(t)] = None if seg is None else ans in seg.get("top3", [seg["top"]])
    first_right = next((s["from"] for s in tl if s["top"] == ans), None)
    locked = None
    for s in reversed(tl):
        if s["top"] != ans:
            break
        locked = s["from"]
    first_top = tl[0]["top"] if tl else None
    return {"right_at": right_at, "top3_at": top3_at, "first_right_turn": first_right, "locked_turn": locked,
            "first_guess_right": None if first_top is None else first_top == ans,
            "final_right": bool(tl) and tl[-1]["top"] == ans}


def grade_my_decks(games: list[AccuracyGame], guesser: Guesser, regrade: bool = False) -> int:
    """Name the meta archetype closest to my own list (whole main deck), once per game."""
    cache: dict[tuple, dict] = {}
    n = 0
    for r in games:
        if not r.my_deck_cards or (r.my_archetype and not regrade):
            continue
        key = tuple(sorted(r.my_deck_cards.items()))
        if key not in cache:
            g = guesser.guess(_as_seen(r.my_deck_cards), game_number=1)
            top = g.top
            if top is None or g.other > top.probability or top.probability < 0.5:
                cache[key] = {"name": OTHER, "p": round(g.other, 3)}
            else:
                cache[key] = {"name": top.name, "p": round(top.probability, 3), "colors": top.colors}
            cache[key]["meta"] = guesser.meta.source
        r.my_archetype = dict(cache[key])
        n += 1
    return n


# ---------------------------------------------------------------- advice
_PASS = re.compile(r"^\s*(pass|no play|do nothing|hold|don'?t (cast|play)|wait|keep mana|end turn)", re.I)
_NO_ATTACK = re.compile(r"\b(no attack|don'?t attack|do not attack|hold back|skip (the )?attack)", re.I)
_NO_BLOCK = re.compile(r"\b(no blocks?|don'?t block|do not block|take (it|the damage))", re.I)
_ALL = re.compile(r"\b(everything|all (of )?(your |my )?(creatures|attackers|in)|alpha|swing with all)\b", re.I)


def _name_forms(name: str) -> list[str]:
    forms = {norm(name)}
    for face in re.split(r"\s*//+\s*", name or ""):
        if face:
            forms.add(norm(face))
            if "," in face:
                forms.add(norm(face.split(",")[0]))      # "Kellan, the Fae-Blooded" -> "kellan"
    return [f for f in forms if len(f) >= 3]


def mentions(text: str, name: str) -> bool:
    t = norm(text)
    return any(re.search(r"(?<![a-z])" + re.escape(f) + r"(?![a-z])", t) for f in _name_forms(name))


def _option_names(dec: DecisionRecord) -> list[str]:
    out = []
    for o in dec.options:
        if ":" in o:
            out.append(o.split(":", 1)[1])
    return out


def compare(play: str, dec: DecisionRecord) -> str:
    """'followed', 'different' or 'unclear' (couldn't tell from the wording)."""
    text = (play or "").strip()
    if not text or not dec.answered:
        return "unclear"
    low = text.lower()
    k = dec.kind
    if k == "mulligan":
        said = "Mulligan" if "mulligan" in low or "mull " in low else "Keep" if "keep" in low else ""
        return "unclear" if not said else "followed" if said == dec.choice_type else "different"
    if k == "play_draw":
        said = "Draw" if re.search(r"\bdraw\b", low) else "Play" if re.search(r"\bplay\b", low) else ""
        return "unclear" if not said else "followed" if said == dec.choice_type else "different"
    if k in ("attack", "block"):
        none_said = bool((_NO_ATTACK if k == "attack" else _NO_BLOCK).search(text)) or bool(_PASS.match(text))
        did = set(dec.choice_names)
        if none_said:
            return "followed" if not did else "different"
        if k == "attack" and _ALL.search(text):
            named = set(_option_names(dec))
        else:
            named = {n for n in set(_option_names(dec)) | did if mentions(text, n)}
        if not named:
            return "unclear"
        return "followed" if named == did else "different"
    if k == "targets":
        if not dec.choice_names:
            return "unclear"
        if any(mentions(text, n) for n in dec.choice_names):
            return "followed"
        others = [n for n in _option_names(dec) if n not in dec.choice_names and mentions(text, n)]
        return "different" if others else "unclear"
    # actions
    advice_pass = bool(_PASS.match(text))
    if dec.choice_type in ("Pass", "FloatMana"):
        if advice_pass:
            return "followed"
        named = [n for n in _option_names(dec) if mentions(text, n)]
        return "different" if named else "unclear"
    if advice_pass:
        return "different"
    if any(mentions(text, n) for n in dec.choice_names):
        return "followed"
    named = [n for n in _option_names(dec) if mentions(text, n)]
    return "different" if named else "unclear"


def _describe(dec: DecisionRecord) -> str:
    if dec.choice_type in ("Attack", "Block", "Target"):
        verb = {"Attack": "Attack with", "Block": "Block with", "Target": "Target"}[dec.choice_type]
        return f"{verb} {', '.join(dec.choice_names)}"
    if dec.choice_names:
        return f"{dec.choice_type} {', '.join(dec.choice_names)}"
    return dec.choice_type or "?"


def grade_advice(games: list[AccuracyGame], journal: Iterable[dict]) -> int:
    """Join journal lines to the decisions they answered. Keeps earlier review verdicts."""
    index: dict[tuple, tuple[AccuracyGame, DecisionRecord]] = {}
    combat: dict[tuple, tuple[AccuracyGame, DecisionRecord]] = {}
    for r in games:
        for d in r.decisions:
            for m in d.msg_ids or [d.msg_id]:
                index[(r.match_id, r.game_number, m)] = (r, d)
            if d.kind in ("attack", "block"):
                combat[(r.match_id, r.game_number, d.turn, d.kind)] = (r, d)
    old_reviews = {}
    for r in games:
        for a in r.advice:
            if a.get("review"):
                old_reviews[(r.match_id, r.game_number, a.get("decision_msg"), a.get("play"))] = a["review"]
        r.advice = []
    n = 0
    for e in journal:
        mid, gn = e.get("match_id"), e.get("game_number")
        hit = index.get((mid, gn, e.get("decision_msg")))
        if hit is None and e.get("kind") in ("attack", "block"):
            hit = combat.get((mid, gn, e.get("turn"), e.get("kind")))
        if hit is None:
            continue
        r, d = hit
        verdict = "late" if e.get("late") else compare(e.get("play", ""), d)
        row = {"decision_msg": e.get("decision_msg"), "turn": d.turn, "phase": d.phase, "kind": d.kind,
               "play": e.get("play", ""), "did": _describe(d), "verdict": verdict,
               "backend": e.get("backend", ""), "model": e.get("model", ""),
               "situation": e.get("situation", "")}
        rv = old_reviews.get((mid, gn, row["decision_msg"], row["play"]))
        if rv:
            row["review"] = rv
        # One row per decision: a newer suggestion for the same prompt replaces an older one.
        r.advice = [a for a in r.advice if a["decision_msg"] != row["decision_msg"]] + [row]
        n += 1
    return n


def advice_correct(row: dict) -> Optional[bool]:
    """True/False when known, None when it can't be scored (late, unclear, not reviewed)."""
    v = row.get("verdict")
    if v == "followed":
        return True
    if v == "different":
        rv = (row.get("review") or {}).get("better")
        if rv in ("suggested", "same"):
            return True
        if rv == "yours":
            return False
    return None
