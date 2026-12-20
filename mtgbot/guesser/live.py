"""Glue for the log reader: keep the meta loaded (refreshing it in the background when old)
and turn a match into a guess, recomputing only when the opponent shows something new."""

from __future__ import annotations

import os
import threading
from typing import Any, Callable, Optional

from .goldfish import FetchError, fetch_meta
from .guess import Guess, Guesser, match_seen
from .meta import default_meta_path, load_meta

DEFAULT_MAX_AGE_DAYS = 3.0


class LiveGuesser:
    def __init__(self, cards: Any = None, meta_path: Optional[str] = None, auto_update: bool = True,
                 max_age_days: float = DEFAULT_MAX_AGE_DAYS,
                 log: Callable[[str], None] = print) -> None:
        self.cards = cards
        self.meta_path = meta_path or default_meta_path()
        self.log = log
        self._lock = threading.Lock()
        self._mtime = None
        self._guesser: Optional[Guesser] = None
        self._last_key = None
        self._last_guess: Optional[Guess] = None
        self.updating = False
        self._reload()
        meta = self._guesser.meta if self._guesser else None
        stale = meta is None or not meta.fetched_at or (meta.age_days or 0) > max_age_days
        if auto_update and stale:
            threading.Thread(target=self._update, daemon=True).start()

    def _reload(self) -> None:
        try:
            mtime = os.path.getmtime(self.meta_path)
        except OSError:
            mtime = None
        if self._guesser is not None and mtime == self._mtime:
            return
        meta = load_meta(self.meta_path)
        with self._lock:
            self._guesser = Guesser(meta, self.cards)
            self._mtime = mtime
            self._last_key = None

    def _update(self) -> None:
        self.updating = True
        self.log("Deck guesser: refreshing the Standard meta from MTGGoldfish in the background...")
        try:
            meta = fetch_meta()
            meta.save(self.meta_path)
            self.log(f"Deck guesser: meta updated ({len(meta.archetypes)} archetypes).")
        except FetchError as exc:
            self.log(f"Deck guesser: couldn't update the meta ({exc}). Using what's cached.")
        finally:
            self.updating = False

    @property
    def meta_summary(self) -> str:
        g = self._guesser
        if not g or not g.archetypes:
            return "no meta cached yet" + (" (downloading)" if self.updating else "")
        age = g.meta.age_days
        return (f"{len(g.archetypes)} archetypes from {g.meta.source or 'custom lists'}"
                + (f", {age:.1f} days old" if age is not None else ""))

    def guess_match(self, match: Any) -> Optional[Guess]:
        if match is None or not getattr(match, "games", None):
            return None
        self._reload()
        seen = match_seen(match, self.cards)
        game_number = match.games[-1].game_number
        key = (match.match_id, game_number, tuple(sorted((s["name"], s["copies"]) for s in seen)),
               self._mtime)
        if key == self._last_key and self._last_guess is not None:
            return self._last_guess
        with self._lock:
            guess = self._guesser.guess(seen, game_number=game_number)
        self._last_key, self._last_guess = key, guess
        return guess
