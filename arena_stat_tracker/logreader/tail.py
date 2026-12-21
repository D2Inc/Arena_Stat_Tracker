"""Follow Player.log as Arena writes it."""

from __future__ import annotations

import os
import time
from typing import Callable, Iterator, Optional


def follow(path: str, from_start: bool = True, poll: float = 0.25,
           stop: Optional[Callable[[], bool]] = None,
           on_restart: Optional[Callable[[], None]] = None) -> Iterator[str]:
    """Yield complete lines from ``path`` forever (until ``stop()`` returns True).

    Handles the file not existing yet, and Arena restarting: on launch Arena renames the
    old log to Player-prev.log and starts a fresh Player.log, so a shrinking file or a new
    file identity means "start over from the top" (``on_restart`` is called first).
    """
    fh = None
    ident = None
    partial = ""
    while True:
        if stop and stop():
            break
        if fh is None:
            try:
                fh = open(path, encoding="utf-8", errors="replace", newline="")
            except OSError:
                time.sleep(1.0)
                continue
            st = os.fstat(fh.fileno())
            ident = (st.st_ino, st.st_dev) if st.st_ino else None
            if not from_start:
                fh.seek(0, os.SEEK_END)
            from_start = True  # after the first open, always read new files from the top
            partial = ""

        chunk = fh.readline()
        if chunk:
            if chunk.endswith("\n"):
                yield partial + chunk
                partial = ""
            else:
                partial += chunk  # Arena is mid-write; wait for the rest
            continue

        # No new data: check whether the file was replaced or truncated.
        try:
            st = os.stat(path)
        except OSError:
            st = None
        restarted = False
        if st is None:
            restarted = False
        elif st.st_size < fh.tell():
            restarted = True
        elif ident and st.st_ino and (st.st_ino, st.st_dev) != ident:
            restarted = True
        if restarted:
            fh.close()
            fh = None
            if on_restart:
                on_restart()
            continue
        time.sleep(poll)
    if fh:
        fh.close()
