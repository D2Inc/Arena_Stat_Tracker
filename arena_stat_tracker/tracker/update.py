"""Update check for the installed app.

On start (and once a day while open) the app asks GitHub for the latest release of
the public repo (PUBLIC_REPO). If it's newer than this version, the window shows "Update available" with
an Update now button: it downloads the new installer and SHA256SUMS.txt from that release,
checks the installer's SHA-256 against it, runs the installer quietly and closes the app; the
installer reopens it when done. Your games and settings live in the data folder, not the app
folder, so an update never touches them.

The request sends nothing about you: a plain GET of the public releases page.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .. import __version__
from . import PUBLIC_REPO as REPO

LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
# Releases before the rename (0.6.4 and older) look for MTGBotTracker-Setup-*.exe, so the release
# also carries a copy under that name; accept either here.
INSTALLER = re.compile(r"^(ArenaStatTracker|MTGBotTracker)-Setup-[\w.\-]+\.exe$")
STORE_MARKER = "STORE_PACKAGE"      # a file only the Microsoft Store package has
INSTALLER_ARGS = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]


@dataclass
class Release:
    version: str
    page: str
    installer_url: str
    installer_name: str
    sums_url: str


def parse_version(v: str) -> tuple[int, ...]:
    m = re.match(r"^v?(\d+(?:\.\d+)*)", (v or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def newer(latest: str, current: str = __version__) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def _get(url: str, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "arena-stat-tracker",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def release_from_json(data: dict) -> Optional[Release]:
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    assets = {a.get("name", ""): a.get("browser_download_url", "") for a in data.get("assets", [])}
    inst = next((n for n in sorted(assets, key=lambda n: not n.startswith("ArenaStatTracker"))
                 if INSTALLER.match(n)), None)
    if not inst or not assets.get("SHA256SUMS.txt"):
        return None
    return Release(version=str(data.get("tag_name", "")).lstrip("v"), page=data.get("html_url") or RELEASES_PAGE,
                   installer_url=assets[inst], installer_name=inst, sums_url=assets["SHA256SUMS.txt"])


def check(get: Callable[[str], bytes] = _get) -> Optional[Release]:
    """The latest release if it's newer than this app, else None. Raises on network errors."""
    rel = release_from_json(json.loads(get(LATEST).decode("utf-8")))
    return rel if rel and newer(rel.version) else None


def expected_hash(sums: str, name: str) -> Optional[str]:
    for line in sums.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    return None


def download(rel: Release, folder: Optional[str] = None, get: Callable[[str], bytes] = _get) -> str:
    """Download the installer and check it against the release's SHA256SUMS.txt."""
    want = expected_hash(get(rel.sums_url).decode("utf-8", "replace"), rel.installer_name)
    if not want:
        raise ValueError("the release has no checksum for its installer")
    data = get(rel.installer_url)
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise ValueError("the downloaded installer doesn't match its checksum; nothing was run")
    folder = folder or os.path.join(tempfile.gettempdir(), "arena-update")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, rel.installer_name)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def store_package() -> bool:
    """True when running as the Microsoft Store (MSIX) app. The Store updates it, so the app
    never checks GitHub or runs an installer then. The live deck guess is left out of it too
    (see guesswin.available). build_msix.ps1 puts STORE_MARKER beside the exe; asking Windows is
    the fallback."""
    if getattr(sys, "frozen", False) and os.path.exists(
            os.path.join(os.path.dirname(sys.executable), STORE_MARKER)):
        return True
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        length = ctypes.c_uint32(0)
        # ERROR_INSUFFICIENT_BUFFER (122) means there is a package; APPMODEL_ERROR_NO_PACKAGE (15700) means not.
        return ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(length), None) == 122
    except Exception:
        return False


def can_self_update() -> bool:
    """Only the installed app updates itself; a source install updates with git pull, and the
    Store app is updated by the Store."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False)) and not store_package()


def run_installer(path: str) -> None:
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([path, *INSTALLER_ARGS], creationflags=flags, close_fds=True)
