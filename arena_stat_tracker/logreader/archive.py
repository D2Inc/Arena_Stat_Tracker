"""Keep copies of Arena logs, since Arena replaces Player.log every launch.

Arena keeps only the current log (Player.log) and the one before it (Player-prev.log).
Each archived copy is named after the session's ``Startup Timestamp`` line, so copying
the same session again just refreshes its file.
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from typing import Optional

from .. import paths

_STAMP_PREFIX = "Startup Timestamp:"
_FORMATS = ("%m/%d/%Y %I:%M:%S %p", "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S",
            "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S")


def session_stamp(log_path: str) -> Optional[str]:
    """Return a filename-safe ``YYYY-MM-DD_HHMMSS`` for the session that wrote this log."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            for _ in range(200):
                line = fh.readline()
                if not line:
                    break
                if line.startswith(_STAMP_PREFIX):
                    raw = line[len(_STAMP_PREFIX):].strip()
                    for fmt in _FORMATS:
                        try:
                            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d_%H%M%S")
                        except ValueError:
                            pass
                    return "".join(c if c.isalnum() else "-" for c in raw)
    except OSError:
        return None
    return None


def archive_log(log_path: str, dest_dir: Optional[str] = None) -> Optional[str]:
    """Copy ``log_path`` into the archive. Returns the archive path, or None if skipped."""
    if not os.path.exists(log_path):
        return None
    dest_dir = dest_dir or paths.archive_dir()
    os.makedirs(dest_dir, exist_ok=True)
    stamp = session_stamp(log_path)
    if not stamp:
        mtime = os.path.getmtime(log_path)
        stamp = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d_%H%M%S") + "_mtime"
    dest = os.path.join(dest_dir, f"Player_{stamp}.log")
    if os.path.exists(dest + ".gz"):
        return None  # this session was already archived and packed
    size = os.path.getsize(log_path)
    if os.path.exists(dest) and os.path.getsize(dest) >= size:
        return None  # already have this session, at least as complete
    tmp = dest + ".part"
    # Arena keeps Player.log open; a plain read-copy works while it's being written.
    with open(log_path, "rb") as src, open(tmp, "wb") as out:
        shutil.copyfileobj(src, out, 1024 * 1024)
    os.replace(tmp, dest)
    return dest


def archive_all(dest_dir: Optional[str] = None) -> list[str]:
    """Archive both Player-prev.log and Player.log. Returns paths written."""
    written = []
    for p in (paths.player_prev_log(), paths.player_log()):
        out = archive_log(p, dest_dir)
        if out:
            written.append(out)
    return written
