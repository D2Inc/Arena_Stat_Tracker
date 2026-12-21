"""Live opponent deck guess: a small always-on-top window beside Arena.

Turned on with the app's "Deck guess" switch (off by default). The watcher then runs with the
deck guesser (``--guess``) and writes its guess into ``live_state.json``; this window reads that
file every second and shows the opponent's likely decks with their chances, from the cards they
have shown so far and the Standard meta (Update meta in the app). No play advice and no web
requests. Each finished game is scored ("called by their turn 2") in ``overlay\\guesses.jsonl``
for the dashboard's Deck guesser page. Not in the Microsoft Store version (see available()).
"""

from __future__ import annotations

import json
import os
from typing import Optional

from .. import paths
from ..guesser.guess import OTHER
from ..overlay.guessscore import GuessScore
from . import update

BG, CARD, FG, MUTED, GREEN = "#0d121b", "#151c28", "#e6ebf2", "#aab4c3", "#5fd39a"


def live_state_path() -> str:
    return os.path.join(paths.data_dir(), "live_state.json")


def settings_path() -> str:
    return os.path.join(paths.data_dir(), "tracker", "app.json")


def available() -> bool:
    """The Microsoft Store version has no live deck guess, whatever the settings file says (the
    regular installer's settings are in the same folder)."""
    return not update.store_package()


def guess_enabled() -> bool:
    if not available():
        return False
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            return bool(json.load(fh).get("deck_guess"))
    except (OSError, ValueError, AttributeError):
        return False


def set_guess_enabled(on: bool) -> None:
    s: dict = {}
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            s = json.load(fh)
    except (OSError, ValueError):
        pass
    s["deck_guess"] = bool(on)
    os.makedirs(os.path.dirname(settings_path()), exist_ok=True)
    with open(settings_path(), "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=1)


def read_snapshot(path: Optional[str] = None) -> Optional[dict]:
    try:
        with open(path or live_state_path(), encoding="utf-8") as fh:
            s = json.load(fh)
        return s if isinstance(s, dict) else None
    except (OSError, ValueError):
        return None


def lines_for(snap: Optional[dict], n: int = 3) -> tuple[str, list[tuple[str, str]]]:
    """(headline, [(deck, chance)]) for the window."""
    if not snap or not snap.get("in_game"):
        return "Waiting for a game...", []
    if not snap.get("guesser_on"):
        return "Starting the deck guesser...", []
    g = snap.get("opponent_guess") or {}
    if g.get("no_meta"):
        return "No meta yet: click Update meta in Arena Stat Tracker.", []
    seen = len({c.get("name") for c in snap.get("opponent_cards_seen") or []})
    if not seen:
        return "No opponent cards seen yet", []
    rows = []
    for a in (g.get("archetypes") or [])[:n]:
        p = float(a.get("probability") or 0)
        if p < 0.01:
            continue
        rows.append(("Off-meta deck" if a.get("name") == OTHER else a.get("name", "?"), f"{round(100 * p)}%"))
    other = float(g.get("other_probability") or 0)
    if other >= 0.05 and all(r[0] != "Off-meta deck" for r in rows):
        rows.append(("Off-meta deck", f"{round(100 * other)}%"))
    return f"From {seen} card{'s' if seen != 1 else ''} they've shown", rows


def open_window(root):
    """The guess window as a Toplevel of the app window; returns it."""
    import tkinter as tk
    win = tk.Toplevel(root)
    win.title("Opponent deck")
    win.configure(bg=BG)
    win.attributes("-topmost", True)
    win.resizable(False, False)
    font, big = ("Segoe UI", 10), ("Segoe UI", 12, "bold")
    tk.Label(win, text="Opponent's deck", bg=BG, fg="#ffffff", font=big).pack(anchor="w", padx=14, pady=(10, 0))
    head = tk.Label(win, text="", bg=BG, fg=MUTED, font=font, anchor="w", justify="left", wraplength=260)
    head.pack(fill="x", padx=14)
    box = tk.Frame(win, bg=CARD, padx=10, pady=8)
    box.pack(fill="x", padx=14, pady=8)
    rows = []
    for i in range(4):
        f = tk.Frame(box, bg=CARD)
        name = tk.Label(f, text="", bg=CARD, fg=FG if i else GREEN, font=big if i == 0 else font, anchor="w")
        pct = tk.Label(f, text="", bg=CARD, fg=FG if i else GREEN, font=big if i == 0 else font, anchor="e")
        name.pack(side="left")
        pct.pack(side="right")
        rows.append((f, name, pct))
    score = tk.Label(win, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
    score.pack(fill="x", padx=14, pady=(0, 10))
    gs = GuessScore(os.path.join(paths.data_dir(), "overlay", "guesses.jsonl"))
    win.minsize(280, 0)

    def tick():
        if not win.winfo_exists():
            return
        snap = read_snapshot()
        try:
            gs.feed(snap)
        except Exception:
            pass
        text, ranked = lines_for(snap)
        head.config(text=text)
        for i, (f, name, pct) in enumerate(rows):
            if i < len(ranked):
                name.config(text=ranked[i][0])
                pct.config(text=ranked[i][1])
                f.pack(fill="x", pady=1)
            else:
                f.pack_forget()
        box.pack(fill="x", padx=14, pady=8, before=score) if ranked else box.pack_forget()
        score.config(text=_score_text(gs))
        win.after(1000, tick)
    tick()
    return win


def _score_text(gs: GuessScore) -> str:
    done = [r for r in gs.done.values() if r.get("settled")]
    if not done:
        return ""
    called = sum(1 for r in done if r.get("called"))
    return f"Called by their turn 2: {called} of {len(done)} games"
