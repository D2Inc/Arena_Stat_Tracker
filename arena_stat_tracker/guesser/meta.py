"""The local metagame cache: archetypes, their share of the meta, and sample decklists.

Stored as JSON in ``%LOCALAPPDATA%\\ArenaStatTracker\\meta\\standard.json``. Extra decks you add by hand
(Arena export text files) live in ``%LOCALAPPDATA%\\ArenaStatTracker\\meta\\custom\\`` and are merged in
when the cache is loaded.
"""

from __future__ import annotations

import glob
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .. import paths

BASIC_LANDS = {"plains", "island", "swamp", "mountain", "forest", "wastes"}
CUSTOM_SHARE = 0.01   # meta share given to a hand-added deck


def meta_dir() -> str:
    return os.path.join(paths.data_dir(), "meta")


def default_meta_path(fmt: str = "standard") -> str:
    return os.path.join(meta_dir(), f"{fmt}.json")


def custom_dir() -> str:
    return os.path.join(meta_dir(), "custom")


def norm(name: str) -> str:
    """Name key that matches Arena names to decklist names.

    Lowercase, accents and curly quotes removed, only the front face of split/double-faced
    cards, and Arena's ``A-`` prefix for rebalanced Alchemy cards dropped.
    """
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.split(" // ")[0].split("///")[0]
    s = re.sub(r"^A-(?=\S)", "", s.strip())
    return re.sub(r"\s+", " ", s).strip().lower()


@dataclass
class Decklist:
    main: dict[str, int] = field(default_factory=dict)
    side: dict[str, int] = field(default_factory=dict)
    source_id: str = ""

    @property
    def main_count(self) -> int:
        return sum(self.main.values())


_LINE = re.compile(r"^\s*(\d+)x?\s+(.+?)\s*$")
_SET_SUFFIX = re.compile(r"\s+\([A-Z0-9_]{2,6}\)\s+\S+$")   # Arena export: "4 Opt (XLN) 65"


def parse_decklist(text: str) -> Decklist:
    """Parse plain text lists: MTGGoldfish downloads, Arena exports, ``sideboard`` markers."""
    deck = Decklist()
    cur = deck.main
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if deck.main:
                cur = deck.side
            continue
        low = line.lower().rstrip(":")
        if low in ("sideboard", "side"):
            cur = deck.side
            continue
        if low in ("deck", "main", "maindeck", "commander", "companion", "about") or low.startswith("name "):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        name = _SET_SUFFIX.sub("", m.group(2)).strip()
        cur[name] = cur.get(name, 0) + int(m.group(1))
    return deck


@dataclass
class Archetype:
    name: str
    meta_share: float                 # 0..1
    url: str = ""
    count: int = 0                    # decks behind the share figure
    colors: str = ""                  # e.g. "WU"
    key_cards: list[str] = field(default_factory=list)
    decks: list[Decklist] = field(default_factory=list)
    custom: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Archetype":
        decks = [Decklist(main=x.get("main", {}), side=x.get("side", {}),
                          source_id=str(x.get("source_id", ""))) for x in d.get("decks", [])]
        return cls(name=d["name"], meta_share=float(d.get("meta_share", 0.0)), url=d.get("url", ""),
                   count=int(d.get("count", 0) or 0), colors=d.get("colors", ""),
                   key_cards=list(d.get("key_cards", [])), decks=decks, custom=bool(d.get("custom")))


@dataclass
class Meta:
    archetypes: list[Archetype] = field(default_factory=list)
    source: str = ""
    fmt: str = "standard"
    fetched_at: str = ""              # ISO-8601 UTC
    path: str = ""

    @property
    def age_days(self) -> Optional[float]:
        if not self.fetched_at:
            return None
        try:
            t = datetime.fromisoformat(self.fetched_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - t).total_seconds() / 86400

    def to_dict(self) -> dict:
        return {"source": self.source, "format": self.fmt, "fetched_at": self.fetched_at,
                "archetypes": [a.to_dict() for a in self.archetypes if not a.custom]}

    def save(self, path: Optional[str] = None) -> str:
        path = path or self.path or default_meta_path(self.fmt)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
        self.path = path
        return path

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "Meta":
        return cls(archetypes=[Archetype.from_dict(a) for a in d.get("archetypes", [])],
                   source=d.get("source", ""), fmt=d.get("format", "standard"),
                   fetched_at=d.get("fetched_at", ""), path=path)


def load_custom(folder: Optional[str] = None) -> list[Archetype]:
    """Every ``*.txt`` in the custom folder is one archetype, named after the file.

    Several files for the same archetype can be named ``Name.txt``, ``Name (2).txt`` and so on.
    """
    folder = folder or custom_dir()
    by_name: dict[str, Archetype] = {}
    for path in sorted(glob.glob(os.path.join(folder, "*.txt"))):
        base = os.path.splitext(os.path.basename(path))[0]
        name = re.sub(r"\s*\(\d+\)$", "", base).strip() or base
        try:
            with open(path, encoding="utf-8-sig") as fh:
                deck = parse_decklist(fh.read())
        except OSError:
            continue
        if not deck.main:
            continue
        deck.source_id = os.path.basename(path)
        a = by_name.setdefault(name, Archetype(name=name, meta_share=CUSTOM_SHARE, custom=True))
        a.decks.append(deck)
    return list(by_name.values())


def load_meta(path: Optional[str] = None, include_custom: bool = True,
              custom_folder: Optional[str] = None) -> Meta:
    """Load the cached meta (empty Meta if there is none yet) plus hand-added decks."""
    path = path or default_meta_path()
    meta = Meta(path=path)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                meta = Meta.from_dict(json.load(fh), path=path)
        except (OSError, ValueError):
            meta = Meta(path=path)
    if include_custom:
        known = {a.name.lower(): a for a in meta.archetypes}
        for c in load_custom(custom_folder):
            if c.name.lower() in known:
                known[c.name.lower()].decks.extend(c.decks)
            else:
                meta.archetypes.append(c)
    return meta
