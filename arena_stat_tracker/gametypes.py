"""Which game type a match was: the format (Standard, Historic, a draft...) and best of 1 or 3.

Arena names each queue with an event id ("Ladder", "Traditional_Ladder", "Timeless_Ladder",
"QuickDraft_ECL_20260223"). Ids with no format in the name are Standard. An event this file
doesn't know keeps its own name, so it is never mixed into another type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

STANDARD = "Standard"

# First match wins, so the longer names come before the shorter ones they contain.
_FORMATS = (
    (r"pick_?two_?draft", "Pick-Two Draft"), (r"premier_?draft", "Premier Draft"),
    (r"quick_?draft", "Quick Draft"), (r"trad(itional)?_?draft", "Traditional Draft"),
    (r"cube", "Cube"), (r"draft", "Draft"), (r"sealed", "Sealed"), (r"jump_?in", "Jump In"),
    (r"midweek|mwm", "Midweek Magic"),
    (r"direct_?game", "Direct challenge"),
    (r"color_?challenge|sparky|npe|precon", "Starter games"),
    (r"brawl_?historic|historic_?brawl", "Brawl"), (r"standard_?brawl|play_brawl$", "Standard Brawl"),
    (r"brawl", "Brawl"),
    (r"gladiator", "Gladiator"), (r"pauper", "Pauper"), (r"timeless", "Timeless"),
    (r"explorer|pioneer", "Pioneer"), (r"historic", "Historic"), (r"alchemy", "Alchemy"),
)
_STANDARD_WORDS = {"ladder", "play", "ranked", "traditional", "trad", "constructed", "cons", "event", "standard",
                   "bestof1", "bestof3", "bo1", "bo3"}
_BO3 = re.compile(r"trad(itional)?(?![a-z])|trad(draft|sealed)|bo3|bestof3", re.I)


@dataclass(frozen=True)
class GameType:
    format: str
    best_of: int
    ranked: bool        # a ranked Constructed ladder

    @property
    def label(self) -> str:
        return f"{self.format} Bo{self.best_of}"

    @property
    def key(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.label.lower()).strip("-")


def format_of(event_id: str) -> str:
    e = (event_id or "").strip()
    if not e:
        return "Unknown"
    for pattern, name in _FORMATS:
        if re.search(pattern, e, re.I):
            return name
    words = [w for w in e.lower().split("_") if w and not w.isdigit()]
    if all(w in _STANDARD_WORDS for w in words):
        return STANDARD
    # A one-off event: its own name without the date and best-of, so repeats of it count together.
    keep = [w for w in re.split(r"[_\s]+", e) if w and not w.isdigit() and w.lower() not in ("bo1", "bo3", "bestof1", "bestof3")]
    return " ".join(keep) or e


def is_standard(event_id: str) -> bool:
    """Only Standard decks can be named: the deck lists the guesser uses are Standard's."""
    return format_of(event_id) == STANDARD


def best_of(event_id: str, known: Optional[int] = None) -> int:
    """``known`` is what the game itself said (or a saved value); the event name can only add to it."""
    if known and known > 1:
        return known
    return 3 if _BO3.search(event_id or "") else 1


def classify(event_id: str, known_best_of: Optional[int] = None) -> GameType:
    return GameType(format_of(event_id), best_of(event_id, known_best_of),
                    "Ladder" in (event_id or "") or "Ranked" in (event_id or ""))


def queue_label(event_id: str, known_best_of: Optional[int] = None) -> str:
    """Short name for the match list: "Ranked", "Play Bo3", "Timeless ranked", "Quick Draft"."""
    if not event_id:
        return "?"
    t = classify(event_id, known_best_of)
    words = {w.lower() for w in event_id.split("_")}
    mode = "ranked" if t.ranked else ("play" if "play" in words else "")
    if t.format == STANDARD:
        name = mode.capitalize() or STANDARD
    else:
        name = f"{t.format} {mode}".strip()
    return name + (f" Bo{t.best_of}" if t.best_of > 1 else "")
