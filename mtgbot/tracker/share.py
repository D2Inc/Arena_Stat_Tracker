"""Optional game sharing for the shuffle study. Off unless you turn it on.

When you turn it on, the app sends your finished games, stripped of anything that names a
person, to the study's inbox. What goes out per game: the cards in your deck (as Arena card
numbers), your opening hands and mulligans, the cards you drew and when, play or draw, the
result, the queue (event), your rank going in, the number of turns, and the game's start time.

What never goes out: your Arena name or account id, your opponent's name, your deck names,
Arena's match ids (replaced by a code made with a random key that never leaves this PC), file
paths, and anything else from your PC.

Each install gets a random sharer id when you opt in. It is the only thing that ties your games
together, and it's how a deletion request finds them. Turning sharing off stops sending at once;
"turn off and delete" also asks the study to delete everything sent under your id, and the next
time you opt in you get a new id.

Settings live in ``<data dir>\\tracker\\sharing.json``. The inbox address is set below (or with
the ``MTGBOT_SHARE_URL`` environment variable for testing). It holds no password: the inbox only
accepts new entries, and the study screens what arrives before using it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
import urllib.request
from typing import Callable, Optional

from .. import paths

SCHEMA = 1
APP = "mtgbot-tracker"

# Where shared games go. "google_form": a Google Form's formResponse address and the entry ids of its
# three questions. "json": a POST endpoint that takes the same three fields as JSON.
INBOX: dict = {
    "type": "google_form",
    "url": "https://docs.google.com/forms/d/e/1FAIpQLSexGzH5izoJ3Fzj5_YEtFvbdkHLP4vL8GhwmTic4VkIxVv5_w/formResponse",
    "fields": {"kind": "entry.181024807", "sharer": "entry.1634064872", "data": "entry.1899093271"},
}

MAX_CHARS = 30_000          # per submission (a Google Sheets cell holds 50,000)
DROP = ("opponent", "deck_name", "deck_id", "source_log", "notes",
        "match_index", "win_streak_in", "loss_streak_in", "game_win_streak_in")

CONSENT_TEXT = (
    "Help the shuffle study (optional)\n\n"
    "If you turn this on, the app sends each finished game to the study's inbox so shuffles "
    "and land luck can be checked across many players, not just one.\n\n"
    "Sent: your deck's cards, opening hands and mulligans, cards drawn and when, play or draw, "
    "result, queue, your rank, turns, and when the game started.\n\n"
    "Never sent: your Arena name or account id, opponent names, deck names, Arena's match ids, "
    "or anything else on your PC.\n\n"
    "Your games are grouped under a random id made for this install. You can turn sharing off "
    "at any time, and \"Turn off and delete\" asks the study to delete everything you sent."
)


def settings_path() -> str:
    return os.path.join(paths.data_dir(), "tracker", "sharing.json")


def load(path: Optional[str] = None) -> dict:
    path = path or settings_path()
    try:
        with open(path, encoding="utf-8") as fh:
            s = json.load(fh)
        if isinstance(s, dict):
            return s
    except (OSError, ValueError):
        pass
    return {"enabled": False}


def save(s: dict, path: Optional[str] = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=1)
    os.replace(tmp, path)


def inbox() -> dict:
    url = os.environ.get("MTGBOT_SHARE_URL")
    if url:
        return {"type": "json", "url": url, "fields": {}}
    return INBOX


def available() -> bool:
    box = inbox()
    if not box.get("url"):
        return False
    return box.get("type") == "json" or all(box.get("fields", {}).values())


def turn_on(path: Optional[str] = None) -> dict:
    """Opt in: a new random sharer id and a local key for match codes."""
    s = load(path)
    if not s.get("sharer"):
        s["sharer"] = secrets.token_hex(8)
        s["key"] = secrets.token_hex(32)
        s["sent"] = []
    s["enabled"] = True
    s["consented_ms"] = int(time.time() * 1000)
    save(s, path)
    return s


def turn_off(path: Optional[str] = None) -> dict:
    s = load(path)
    s["enabled"] = False
    save(s, path)
    return s


def match_code(match_id: str, key: str) -> str:
    return hmac.new(bytes.fromhex(key), match_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def anonymize(rec: dict, key: str) -> dict:
    d = {k: v for k, v in rec.items() if k not in DROP}
    d["match_id"] = match_code(str(rec.get("match_id", "")), key)
    return d


def shareable(rec: dict) -> bool:
    return rec.get("result") in ("win", "loss", "draw") and bool(rec.get("deck"))


def batches(games: list[dict], limit: int = MAX_CHARS) -> list[list[dict]]:
    out: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for g in games:
        n = len(json.dumps(g, separators=(",", ":"))) + 1
        if cur and size + n > limit - 200:
            out.append(cur)
            cur, size = [], 0
        cur.append(g)
        size += n
    if cur:
        out.append(cur)
    return out


def _post(kind: str, sharer: str, data: str, timeout: float = 20) -> None:
    box = inbox()
    if box.get("type") == "json":
        body = json.dumps({"kind": kind, "sharer": sharer, "data": data}).encode("utf-8")
        req = urllib.request.Request(box["url"], data=body, headers={"Content-Type": "application/json"})
    else:
        f = box["fields"]
        body = urllib.parse.urlencode({f["kind"]: kind, f["sharer"]: sharer, f["data"]: data}).encode("utf-8")
        req = urllib.request.Request(box["url"], data=body,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    req.add_header("User-Agent", APP)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 400:
            raise OSError(f"inbox answered {resp.status}")


def pending(records: list[dict], s: dict) -> list[dict]:
    """Anonymized games not sent yet."""
    sent = set(s.get("sent", []))
    out = []
    for r in records:
        if not shareable(r):
            continue
        a = anonymize(r, s["key"])
        if f'{a["match_id"]}:{a.get("game_number")}' not in sent:
            out.append(a)
    return out


def preview(records: list[dict], path: Optional[str] = None) -> list[dict]:
    """Exactly what would be sent, for the consent screen's "show me" (uses a throwaway key)."""
    s = load(path)
    key = s.get("key") or secrets.token_hex(32)
    return [anonymize(r, key) for r in records if shareable(r)]


def send_pending(records: list[dict], path: Optional[str] = None,
                 post: Callable[[str, str, str], None] = _post) -> int:
    """Send games not sent yet. Does nothing unless sharing is on. Returns games sent."""
    s = load(path)
    if not s.get("enabled") or not s.get("sharer") or (post is _post and not available()):
        return 0
    todo = pending(records, s)
    n = 0
    for chunk in batches(todo):
        payload = json.dumps({"schema": SCHEMA, "games": chunk}, separators=(",", ":"))
        post("games", s["sharer"], payload)
        s.setdefault("sent", []).extend(f'{g["match_id"]}:{g.get("game_number")}' for g in chunk)
        s["last_sent_ms"] = int(time.time() * 1000)
        save(s, path)           # after each batch, so a failure later doesn't resend this one
        n += len(chunk)
    return n


def delete_and_turn_off(path: Optional[str] = None,
                        post: Callable[[str, str, str], None] = _post) -> bool:
    """Turn sharing off and ask the study to delete everything sent under this install's id.

    The local id is forgotten only after the request went through, so a failed request can be
    tried again. Returns True when the request was sent."""
    s = load(path)
    s["enabled"] = False
    save(s, path)
    if not s.get("sharer"):
        return True
    if s.get("sent"):
        post("delete", s["sharer"], json.dumps({"schema": SCHEMA}))
    for k in ("sharer", "key", "sent", "last_sent_ms"):
        s.pop(k, None)
    save(s, path)
    return True


def status_text(path: Optional[str] = None) -> str:
    if not available():
        return "Sharing for the shuffle study: not available yet"
    s = load(path)
    if not s.get("enabled"):
        return "Sharing for the shuffle study: off"
    return f"Sharing for the shuffle study: on ({len(s.get('sent', []))} games sent)"


def share_from_history(path: Optional[str] = None) -> int:
    """Send any unsent games from the lifetime history (shuffle\\games.json)."""
    s = load(path)
    if not s.get("enabled") or not available():
        return 0
    from ..shuffle.collect import load_records, records_path
    return send_pending([r.to_dict() for r in load_records(records_path())], path)
