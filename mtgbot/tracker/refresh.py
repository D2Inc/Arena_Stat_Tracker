"""Refresh every local stats file when a match ends.

The watcher calls :func:`after_match` once a match is over (the shuffle history and the game
database are already updated by then). In a background thread it:

1. grades the new games' deck guesses into the accuracy history (``mtgbot-accuracy`` on the
   current log only, so it takes seconds, not minutes);
2. syncs both histories into the game database;
3. rewrites today's and this week's recaps (``<data dir>\\recap``);
4. rebuilds the stats dashboard, which open tabs and the tracker app pick up by themselves;
5. writes ``<data dir>\\tracker\\last_refresh.json`` (time and game count) for anything that
   wants to know the stats changed.

Free and local: no Claude, no web. A failure in one step never stops the others or the
watcher, and only one refresh runs at a time (a second request while one runs is folded in).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import threading
import time
from typing import Callable, Optional

from .. import paths

_lock = threading.Lock()
_pending = threading.Event()


def _quiet(fn, argv: list[str]) -> None:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            fn(argv)
        except SystemExit:
            pass


def refresh(log_path: Optional[str] = None, note: Callable[[str], None] = lambda s: None) -> dict:
    """Run every step now (in this thread). Returns what happened per step."""
    done: dict[str, str] = {}

    def step(name: str, fn) -> None:
        try:
            fn()
            done[name] = "ok"
        except Exception as exc:
            done[name] = f"{type(exc).__name__}: {str(exc)[:80]}"
            note(f"Stats refresh: {name} failed ({done[name]})")

    def accuracy():
        from ..accuracy.cli import main as accuracy_main
        _quiet(accuracy_main, ([log_path] if log_path else []) + ["--json"])

    def database():
        from . import db
        conn = db.connect()
        try:
            db.sync_files(conn)
            done["games"] = str(db.count_games(conn))
            from .dashboard import dashboard_path, write_dashboard
            if os.path.exists(dashboard_path()):
                write_dashboard(conn)
        finally:
            conn.close()

    def recaps():
        from ..recap.cli import main as recap_main
        _quiet(recap_main, ["today"])
        _quiet(recap_main, ["week"])

    step("accuracy", accuracy)
    step("recap", recaps)
    step("database", database)      # last, so the dashboard has the graded games
    try:
        out = os.path.join(paths.data_dir(), "tracker", "last_refresh.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump({"ms": int(time.time() * 1000), **done}, fh)
    except OSError:
        pass
    return done


def after_match(log_path: Optional[str] = None, note: Callable[[str], None] = lambda s: None) -> None:
    """Start a refresh in the background; requests during a running refresh are folded in."""
    _pending.set()

    def run():
        while _pending.is_set():
            if not _lock.acquire(blocking=False):
                return              # the running refresh will see _pending and go again
            try:
                _pending.clear()
                res = refresh(log_path, note)
                if all(v == "ok" for k, v in res.items() if k != "games"):
                    note(f"Stats refreshed ({res.get('games', '?')} games)")
            finally:
                _lock.release()
    threading.Thread(target=run, daemon=True).start()
