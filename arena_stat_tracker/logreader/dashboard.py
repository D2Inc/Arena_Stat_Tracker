"""The live screen for ``arena-log watch``: one page that redraws in place.

Layout, top to bottom: game header, opponent, you, the stack, the opponent deck guess with
"watch for" cards, the last few plays, and status notes. Lands are grouped and counted so the
board fits on a line or two.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
import time
from collections import Counter
from typing import Optional

PHASES = {"Beginning": "Beginning", "Main1": "Main 1", "Combat": "Combat", "Main2": "Main 2",
          "Ending": "End"}


class Style:
    """ANSI colours, switched off for plain output (tests, pipes, --no-color)."""

    def __init__(self, enabled: bool) -> None:
        self.on = enabled

    def _w(self, code: str, s: str) -> str:
        return f"\x1b[{code}m{s}\x1b[0m" if self.on and s else s

    def bold(self, s: str) -> str: return self._w("1", s)
    def dim(self, s: str) -> str: return self._w("2", s)
    def red(self, s: str) -> str: return self._w("91", s)
    def green(self, s: str) -> str: return self._w("92", s)
    def yellow(self, s: str) -> str: return self._w("93", s)
    def cyan(self, s: str) -> str: return self._w("96", s)
    def magenta(self, s: str) -> str: return self._w("95", s)


def enable_ansi() -> bool:
    """Turn on colour escape codes in the Windows console. False if output isn't a terminal."""
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return False
    if sys.platform == "win32":
        os.system("")   # enables virtual-terminal processing in conhost / Windows Terminal
    return True


def _width() -> int:
    return max(60, min(110, shutil.get_terminal_size((90, 40)).columns - 1))


def _plain(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


def _wrap(label: str, items: list[str], width: int, indent: int = 4, lead: str = "") -> list[str]:
    """``label  a, b, c`` wrapped at item boundaries, lined up under the first item."""
    pad = " " * indent
    head = pad + label + " " * max(1, 8 - len(_plain(label))) + (lead + " " if lead else "")
    if not items:
        return [head + "-"]
    lines, cur = [], head
    for i, it in enumerate(items):
        piece = it + ("," if i < len(items) - 1 else "")
        if cur != head and len(_plain(cur)) + 1 + len(_plain(piece)) > width:
            lines.append(cur)
            cur = " " * len(_plain(head)) + piece
        else:
            cur = (cur + " " + piece) if cur != head else head + piece
    lines.append(cur)
    return lines


def _counted(names: list[str]) -> list[str]:
    c = Counter(names)
    return [f"{n} x{k}" if k > 1 else n for n, k in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))]


def _perm(o: dict, st: Style) -> str:
    s = o["name"]
    if "pt" in o:
        s += " " + st.bold(o["pt"])
    if o.get("counters"):
        s += " [" + ", ".join(f"{k.replace('CounterType_', '')} {v}" for k, v in o["counters"].items()) + "]"
    if o.get("token"):
        s += st.dim(" (token)")
    if o.get("tapped"):
        s += st.dim(" (tapped)")
    return s


def _board(objs: list[dict], st: Style, width: int) -> list[str]:
    lands = [o for o in objs if "Land" in (o.get("types") or [])]
    others = [o for o in objs if o not in lands and not o.get("attached_to")]
    attached = [o for o in objs if o not in lands and o.get("attached_to")]
    lines = []
    if lands:
        untapped = sum(1 for o in lands if not o.get("tapped"))
        lines += _wrap("Lands", _counted([o["name"] for o in lands]), width,
                       lead=st.bold(f"{untapped}/{len(lands)} untapped") + " ·")
    lines += _wrap("Board", [_perm(o, st) for o in others] + [st.dim("+ " + o["name"]) for o in attached],
                   width)
    return lines


def _life(v, st: Style) -> str:
    if v is None:
        return "?"
    s = str(v)
    if v <= 5:
        return st.red(st.bold(s))
    if v <= 10:
        return st.yellow(st.bold(s))
    return st.green(st.bold(s))


def _bar(p: float, n: int = 12) -> str:
    full = int(round(p * n))
    return "█" * full + "░" * (n - full)


def _event(text: str, my_seat: Optional[int], opp_seat: Optional[int]) -> str:
    if my_seat:
        text = re.sub(rf"\bP{my_seat}\b", "You", text)
    if opp_seat:
        text = re.sub(rf"\bP{opp_seat}\b", "Opp", text)
    return text


def _advice(snap: dict, st: Style, width: int) -> list[str]:
    lines = []
    if snap.get("ranked"):
        lines.append(" " + st.red("Ranked match: live advice may break Arena's rules and risk your account."))
    a = snap.get("advice")
    if not a:
        lines.append(" " + st.bold("ADVICE") + st.dim("  waiting for a decision"))
        return lines
    when = f"T{a.get('turn')} {PHASES.get((a.get('phase') or '').split('/')[0], a.get('phase') or '')}"
    if a["status"] == "thinking":
        lines.append(" " + st.bold("ADVICE") + "  " + st.yellow("thinking...") + st.dim(f"  ({when})"))
        return lines
    if a["status"] == "error":
        lines.append(" " + st.bold("ADVICE") + "  " + st.red(a.get("error") or "failed") + st.dim(f"  ({when})"))
        return lines
    took = "cached" if a.get("cached") else f"{a.get('seconds', 0):.0f}s"
    tag = st.dim(f"  ({when}, {took})")
    lines.extend(_words(st.bold("ADVICE"), a.get("play") or "?", width, st.green, st.bold) )
    lines[-1] += tag
    if a.get("reason"):
        lines.extend(_words("", a["reason"], width))
    if a.get("watch_out"):
        lines.extend(_words(st.yellow("Careful"), a["watch_out"], width))
    return lines


def _words(label: str, text: str, width: int, *styles) -> list[str]:
    """Word-wrap free text under a short label (for advice sentences)."""
    head = " " + label + " " * max(1, 8 - len(_plain(label)))
    pad = " " * len(_plain(head))
    out = []
    for i, line in enumerate(textwrap.wrap(text, max(20, width - len(pad))) or [""]):
        for fn in styles:
            line = fn(line)
        out.append((head if i == 0 else pad) + line)
    return out


def render(snap: dict, guess: Optional[dict] = None, notes: Optional[list[str]] = None,
           meta_summary: str = "", style: Optional[Style] = None, width: Optional[int] = None,
           events: int = 4) -> str:
    st = style or Style(False)
    W = width or _width()
    rule = st.dim("─" * W)
    out: list[str] = []
    if not snap.get("me") or not snap.get("turn"):
        out.append(st.cyan("═" * W))
        out.append(st.bold(" Arena Stats") + "  ·  waiting for a game")
        out.append(st.cyan("═" * W))
        if meta_summary:
            out.append(" Deck guesser: " + meta_summary)
        for n in (notes or [])[-5:]:
            out.append(st.dim(" " + n))
        return "\n".join(out)

    me, opp = snap["me"], snap["opponent"]
    phase = PHASES.get(snap.get("phase") or "", snap.get("phase") or "")
    whose = st.green(st.bold("YOUR TURN")) if snap.get("my_turn") else st.magenta(st.bold("OPPONENT'S TURN"))
    tag = st.red("RANKED") if snap.get("ranked") else (snap.get("event_id") or "")
    out.append(st.cyan("═" * W))
    out.append(f" {st.bold('Arena Stats')}  ·  Game {snap.get('game_number')}  ·  Turn {snap.get('turn')}  ·  "
               f"{whose} {st.dim('(' + phase + ')') if phase else ''}   {tag}")
    out.append(st.cyan("═" * W))
    if snap.get("advisor_on"):
        out.extend(_advice(snap, st, W))
        out.append(rule)

    def player(title: str, p: dict, mine: bool) -> None:
        name = p.get("name") or ""
        life = p.get("life")
        head = (f" {st.bold(title)}{' ' * (9 - len(title))} {name[:20]:<20}  Life {_life(life, st)}"
                f"{' ' * max(1, 4 - len(str(life)))} "
                f"Hand {p.get('hand')}  Library {p.get('library')}  Graveyard {len(p.get('graveyard', []))}")
        out.append(head)
        out.extend(_board(p.get("battlefield", []), st, W))
        if mine:
            out.extend(_wrap("Hand", [o["name"] for o in p.get("hand_cards", [])], W))

    player("OPPONENT", opp, False)
    out.append("")
    player("YOU", me, True)
    if snap.get("stack"):
        out.append("")
        out.extend(_wrap(st.yellow("STACK"), [s["name"] for s in snap["stack"]], W, indent=1))

    out.append(rule)
    seen = snap.get("opponent_cards_seen", [])
    if guess and not guess.get("no_meta") and seen:
        out.append(" " + st.bold("OPPONENT'S DECK") + st.dim("  (best guess from cards seen)"))
        shown = 0
        for a in guess.get("archetypes", []):
            if a["probability"] < 0.03 or shown >= 3:
                break
            shown += 1
            out.append(f"   {a['probability']:>4.0%}  {st.yellow(_bar(a['probability']))}  {a['name']}"
                       + st.dim(f"  ({a.get('colors') or '?'})"))
        other = guess.get("other_probability", 0)
        if other >= 0.05:
            out.append(f"   {other:>4.0%}  {st.dim(_bar(other))}  {st.dim('something off-meta')}")
        unseen = [c["name"] for c in guess.get("likely_unseen", [])[:6]]
        if unseen:
            out.extend(_wrap(st.bold("Watch"), unseen, W, indent=1))
    elif guess and guess.get("no_meta"):
        out.append(" " + st.bold("OPPONENT'S DECK") + "  no meta yet: run  arena-deck update")
    else:
        out.append(" " + st.bold("OPPONENT'S DECK") + st.dim("  (no cards seen yet)"))
    if seen:
        out.extend(_wrap(st.dim("Seen"), [f"{s['name']} x{s['copies']}" if s["copies"] > 1 else s["name"]
                                          for s in seen], W, indent=1))

    recent = snap.get("recent_events", [])[-events:]
    if recent:
        out.append(rule)
        my_seat, opp_seat = me.get("seat"), opp.get("seat")
        for e in recent:
            out.append(st.dim("   " + _event(e, my_seat, opp_seat)))
    out.append(rule)
    foot = f" Updated {time.strftime('%H:%M:%S')}"
    if meta_summary:
        foot += f"  ·  deck data: {meta_summary}"
    out.append(st.dim(foot))
    for n in (notes or [])[-3:]:
        out.append(st.dim(" " + n))
    return "\n".join(out)


class Screen:
    """Redraws the dashboard in place (or prints it, in scroll mode)."""

    def __init__(self, scroll: bool = False, color: bool = True) -> None:
        self.scroll = scroll
        self.ansi = enable_ansi() if color else False
        self.style = Style(self.ansi)
        self._last = ""

    def draw(self, text: str) -> None:
        if text == self._last:
            return
        self._last = text
        if self.scroll or not sys.stdout.isatty():
            print("\n" + text, flush=True)
        elif self.ansi:
            sys.stdout.write("\x1b[H\x1b[2J\x1b[3J" + text + "\n")
            sys.stdout.flush()
        else:
            os.system("cls" if sys.platform == "win32" else "clear")
            print(text, flush=True)
