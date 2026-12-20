"""The advice journal: one JSON line per suggestion the panel showed.

Arena's log has every decision and what you chose, but not what the advisor said, so the
watcher writes that down here as advice appears. ``mtgbot-accuracy`` later joins each line
with the log to see whether you made the same play.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Optional

from .. import paths


def accuracy_dir() -> str:
    return os.path.join(paths.data_dir(), "accuracy")


def journal_path() -> str:
    return os.path.join(accuracy_dir(), "advice.jsonl")


class AdviceJournal:
    """Append each piece of advice once (per match, game and Arena prompt)."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or journal_path()
        self._done: set = set()
        self._lock = threading.Lock()

    def record(self, advice: dict, snap: dict) -> bool:
        """Write ``advice`` (Advice.to_dict() plus "stale") if it's ready and new. Returns True if written."""
        if not advice or advice.get("status") != "ready":
            return False
        match_id = advice.get("match_id") or snap.get("match_id") or ""
        key = (match_id, advice.get("game_number"), advice.get("decision_msg"), advice.get("key"))
        with self._lock:
            if key in self._done:
                return False
            self._done.add(key)
            d = snap.get("decision") or {}
            row = {
                "logged": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "match_id": match_id, "game_number": advice.get("game_number") or snap.get("game_number"),
                "event_id": snap.get("event_id", ""), "turn": advice.get("turn"), "phase": advice.get("phase"),
                "kind": advice.get("kind"), "decision_msg": advice.get("decision_msg") or 0,
                "play": advice.get("play", ""), "reason": advice.get("reason", ""),
                "backend": advice.get("backend", ""), "model": advice.get("model", ""),
                "cached": bool(advice.get("cached")),
                # Shown after the decision was already over (you couldn't have used it).
                "late": bool(advice.get("stale")),
                "options": [o.get("name") or o.get("type") for o in d.get("options", [])]
                if d.get("msg_id") == advice.get("decision_msg") else [],
                "situation": advice.get("prompt", ""),
            }
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError:
                self._done.discard(key)
                return False
        return True


def load_journal(path: Optional[str] = None) -> list[dict]:
    path = path or journal_path()
    out: list[dict] = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue      # a line cut off by a crash
    return out
