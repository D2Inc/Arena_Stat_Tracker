"""Default locations on Windows (overridable everywhere via CLI flags or env vars)."""

from __future__ import annotations

import os
import shutil
import sys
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


def package_family() -> str:
    """This app's package family name when Windows runs it as an installed (Microsoft Store)
    package, else ''. (A source checkout run by the Store's Python doesn't count.)"""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return ""
    try:
        import ctypes
        length = ctypes.c_uint32(256)
        buf = ctypes.create_unicode_buffer(256)
        # 0 = ERROR_SUCCESS; 15700 = APPMODEL_ERROR_NO_PACKAGE
        return buf.value if ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), buf) == 0 else ""
    except Exception:
        return ""


def _local_app_data() -> str:
    return os.environ.get("LOCALAPPDATA") or os.path.join(_home(), ".local", "share")


def installer_data_dir() -> str:
    """The regular installer's data folder (see data_dir)."""
    base = _local_app_data()
    new, old = os.path.join(base, DATA_FOLDER), os.path.join(base, LEGACY_DATA_FOLDER)
    if not os.path.isdir(new) and os.path.isdir(old):
        return old
    return new


def data_dir() -> str:
    """Where the app keeps its own files (games, stats, archives, caches).

    ``ARENA_STATS_DATA_DIR`` (or the older name) wins. Otherwise %LOCALAPPDATA%\\ArenaStatTracker,
    except that a PC which already has the folder older versions used keeps using it, so
    nobody's stats seem to disappear after an update.

    The Microsoft Store version uses its package's own LocalState folder. Windows hides new
    files a Store app makes elsewhere in AppData from other programs, so the browser couldn't
    open the stats page there."""
    override = env("DATA_DIR")
    if override:
        return override
    family = package_family()
    if family:
        return os.path.join(_local_app_data(), "Packages", family, "LocalState", DATA_FOLDER)
    return installer_data_dir()


def adopt_installer_data() -> bool:
    """First start of the Store version on a PC that has the regular one: copy its stats over, so
    the history carries on. The regular version's folder is only read. True if it copied."""
    if env("DATA_DIR") or not package_family():
        return False
    src, dst = installer_data_dir(), data_dir()
    if os.path.exists(dst) or not os.path.isdir(src):
        return False
    tmp = dst + ".copying"
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        # games.db is left out: it may be in use, and it's rebuilt from the json files beside it.
        shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("games.db*", "*.log", "live_state.json"))
        os.replace(tmp, dst)
        return True
    except (OSError, shutil.Error):
        shutil.rmtree(tmp, ignore_errors=True)
        return False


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
