"""Default locations on Windows (overridable everywhere via CLI flags or env vars)."""

from __future__ import annotations

import os
from typing import Optional


def env(name: str) -> Optional[str]:
    """Setting ``name`` from the environment: ARENA_STATS_<name>, or the older setting name."""
    return os.environ.get("ARENA_STATS_" + name) or os.environ.get("MTGBOT_" + name)  # keep-name


def _home() -> str:
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def arena_log_dir() -> str:
    override = env("ARENA_LOG_DIR")
    if override:
        return override
    return os.path.join(_home(), "AppData", "LocalLow", "Wizards Of The Coast", "MTGA")


def player_log() -> str:
    return os.path.join(arena_log_dir(), "Player.log")


def player_prev_log() -> str:
    return os.path.join(arena_log_dir(), "Player-prev.log")


DATA_FOLDER = "ArenaStatTracker"
LEGACY_DATA_FOLDER = "mtgbot"  # keep-name: installs up to 0.6.4 keep using their existing folder


def data_dir() -> str:
    """Where the app keeps its own files (games, stats, archives, caches).

    ``ARENA_STATS_DATA_DIR`` (or the older name) wins. Otherwise %LOCALAPPDATA%\\ArenaStatTracker,
    except that a PC which already has the folder older versions used keeps using it, so
    nobody's stats seem to disappear after an update."""
    override = env("DATA_DIR")
    if override:
        return override
    base = os.environ.get("LOCALAPPDATA") or os.path.join(_home(), ".local", "share")
    new, old = os.path.join(base, DATA_FOLDER), os.path.join(base, LEGACY_DATA_FOLDER)
    if not os.path.isdir(new) and os.path.isdir(old):
        return old
    return new


def archive_dir() -> str:
    return os.path.join(data_dir(), "logs")


def cache_dir() -> str:
    return os.path.join(data_dir(), "cache")


def arena_install_candidates(log_path: Optional[str] = None) -> list[str]:
    """Likely Arena install folders. The log's first lines name the real one."""
    found: list[str] = []
    override = env("ARENA_INSTALL_DIR")
    if override:
        found.append(override)
    for log in filter(None, [log_path, player_log(), player_prev_log()]):
        d = install_dir_from_log(log)
        if d:
            found.append(d)
    for drive in ("C:", "D:", "E:"):
        for sub in (r"\Program Files\Wizards of the Coast\MTGA",
                    r"\Program Files (x86)\Wizards of the Coast\MTGA",
                    r"\Program Files\Epic Games\MagicTheGathering",
                    r"\Program Files (x86)\Steam\steamapps\common\MTGA"):
            found.append(drive + sub)
    seen, out = set(), []
    for d in found:
        if d not in seen and os.path.isdir(d):
            seen.add(d)
            out.append(d)
    return out


def install_dir_from_log(log_path: str) -> Optional[str]:
    """Read the ``Mono path[0] = '<install>/MTGA_Data/Managed'`` line at the top of a log."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            for _ in range(50):
                line = fh.readline()
                if not line:
                    break
                if line.startswith("Mono path[0] = '") and "/MTGA_Data/Managed" in line:
                    return line.split("'", 2)[1].rsplit("/MTGA_Data/Managed", 1)[0]
    except OSError:
        return None
    return None
