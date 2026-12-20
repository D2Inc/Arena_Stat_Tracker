"""Card lookup by Arena ``grpId``.

Preferred source is Arena's own card database (an SQLite file named
``Raw_CardDatabase_<hash>.mtga`` under ``<Arena install>/MTGA_Data/Downloads/Raw``). It has
every card Arena knows, including digital-only and brand-new cards. If it can't be found,
lookups fall back to Scryfall's ``/cards/arena/<id>`` endpoint, cached on disk.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Optional

from . import paths

_MANA_TOKEN = re.compile(r"o(\([^)]*\)|[0-9]+|[A-Z])")


@dataclass
class Card:
    grp_id: int
    name: str
    mana_cost: str = ""
    types: list[str] = field(default_factory=list)
    subtypes: list[str] = field(default_factory=list)
    set_code: str = ""
    is_token: bool = False
    power: str = ""
    toughness: str = ""

    @property
    def mana_value(self) -> int:
        total = 0
        for sym in re.findall(r"\{([^}]*)\}", self.mana_cost):
            if sym.isdigit():
                total += int(sym)
            elif sym not in ("X", "Y", "Z"):
                total += 1
        return total

    @property
    def is_land(self) -> bool:
        return "Land" in self.types

    def to_dict(self) -> dict:
        d = asdict(self)
        d["mana_value"] = self.mana_value
        return d


def arena_mana_to_braces(text: str) -> str:
    """Arena stores costs like ``o2oGoG``; turn that into ``{2}{G}{G}``."""
    if not text:
        return ""
    out = []
    for tok in _MANA_TOKEN.findall(text):
        tok = tok.strip("()")
        out.append("{" + tok + "}")
    return "".join(out)


def arena_text_symbols(text: str) -> str:
    """Rules text writes symbols as ``{oT}`` or ``{o3oGoG}``; make them ``{T}``, ``{3}{G}{G}``."""
    return re.sub(r"\{(o[^}]*)\}", lambda m: arena_mana_to_braces(m.group(1)), text or "")


class CardDB:
    def __init__(self, arena_db_path: Optional[str] = None, use_scryfall: bool = True,
                 cache_dir: Optional[str] = None) -> None:
        self._cache: dict[int, Card] = {}
        self._conn: Optional[sqlite3.Connection] = None
        self._loc_cache: dict[int, str] = {}
        self._text_cache: dict[int, str] = {}
        self._enum_names: dict[tuple[str, int], str] = {}
        self._by_name: Optional[dict[str, int]] = None
        self.arena_db_path = arena_db_path
        self.use_scryfall = use_scryfall
        self.cache_dir = cache_dir or paths.cache_dir()
        self._scry_path = os.path.join(self.cache_dir, "scryfall_arena_cache.json")
        self._scry: dict[str, dict] = {}
        self._scry_dirty = False
        self._last_scry_call = 0.0
        if arena_db_path:
            self._open_arena(arena_db_path)
        if use_scryfall and os.path.exists(self._scry_path):
            try:
                with open(self._scry_path, encoding="utf-8") as fh:
                    self._scry = json.load(fh)
            except (OSError, ValueError):
                self._scry = {}

    # ---------- discovery ----------
    @classmethod
    def auto(cls, install_dir: Optional[str] = None, use_scryfall: bool = True) -> "CardDB":
        return cls(find_arena_card_db(install_dir), use_scryfall=use_scryfall)

    @property
    def source(self) -> str:
        if self._conn is not None:
            return f"Arena card database ({self.arena_db_path})"
        return "Scryfall (online, cached)" if self.use_scryfall else "none"

    # ---------- Arena SQLite ----------
    def _open_arena(self, path: str) -> None:
        uri = "file:" + path.replace("\\", "/") + "?mode=ro"
        self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        for typ, val, loc_id in self._conn.execute("SELECT Type, Value, LocId FROM Enums"):
            if typ in ("CardType", "SubType", "SuperType"):
                name = self._loc(loc_id)
                if name:
                    self._enum_names[(typ, val)] = name

    def _loc(self, loc_id: int) -> str:
        if loc_id in self._loc_cache:
            return self._loc_cache[loc_id]
        rows = self._conn.execute(
            "SELECT Formatted, Loc FROM Localizations_enUS WHERE LocId = ?", (loc_id,)
        ).fetchall()
        text = ""
        # Formatted 0/2 are plain text; 1 carries markup such as <nobr>. Prefer plain.
        for formatted, loc in sorted(rows, key=lambda r: {0: 0, 2: 1}.get(r[0], 2)):
            if loc:
                text = loc
                break
        text = re.sub(r"<[^>]+>", "", text)
        self._loc_cache[loc_id] = text
        return text

    def _enum_list(self, typ: str, csv: str) -> list[str]:
        out = []
        for part in (csv or "").split(","):
            part = part.strip()
            if part.isdigit():
                name = self._enum_names.get((typ, int(part)))
                if name:
                    out.append(name)
        return out

    def _from_arena(self, grp_id: int) -> Optional[Card]:
        row = self._conn.execute(
            "SELECT TitleId, ExpansionCode, OldSchoolManaText, Types, Subtypes, IsToken, "
            "Power, Toughness FROM Cards WHERE GrpId = ?", (grp_id,)
        ).fetchone()
        if not row:
            return None
        title_id, exp, mana, types, subtypes, is_token, power, tough = row
        return Card(
            grp_id=grp_id,
            name=self._loc(title_id) or f"#{grp_id}",
            mana_cost=arena_mana_to_braces(mana or ""),
            types=self._enum_list("CardType", types),
            subtypes=self._enum_list("SubType", subtypes),
            set_code=exp or "",
            is_token=bool(is_token),
            power=str(power or ""),
            toughness=str(tough or ""),
        )

    # ---------- Scryfall ----------
    def _from_scryfall(self, grp_id: int) -> Optional[Card]:
        key = str(grp_id)
        data = self._scry.get(key)
        if data is None:
            wait = 0.1 - (time.monotonic() - self._last_scry_call)
            if wait > 0:
                time.sleep(wait)
            self._last_scry_call = time.monotonic()
            req = urllib.request.Request(
                f"https://api.scryfall.com/cards/arena/{grp_id}",
                headers={"User-Agent": "mtgbot-logreader/0.1", "Accept": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    full = json.load(resp)
                face = (full.get("card_faces") or [{}])[0]
                data = {
                    "name": full.get("name", ""),
                    "mana_cost": full.get("mana_cost") or face.get("mana_cost", ""),
                    "type_line": full.get("type_line", ""),
                    "set": full.get("set", "").upper(),
                    "power": full.get("power") or face.get("power", ""),
                    "toughness": full.get("toughness") or face.get("toughness", ""),
                }
            except urllib.error.HTTPError as exc:
                data = {} if exc.code == 404 else None
            except (urllib.error.URLError, OSError, ValueError):
                data = None
            if data is None:
                return None  # transient failure: don't cache
            self._scry[key] = data
            self._scry_dirty = True
        if not data:
            return None
        type_line = data.get("type_line", "").split("//")[0]
        main, _, sub = type_line.partition("—")
        types = [t for t in main.split() if t not in ("Legendary", "Basic", "Snow", "World", "Token")]
        return Card(grp_id=grp_id, name=data.get("name", f"#{grp_id}"),
                    mana_cost=data.get("mana_cost", ""), types=types, subtypes=sub.split(),
                    set_code=data.get("set", ""), power=data.get("power", ""),
                    toughness=data.get("toughness", ""))

    def save_cache(self) -> None:
        if not self._scry_dirty:
            return
        os.makedirs(self.cache_dir, exist_ok=True)
        tmp = self._scry_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._scry, fh)
        os.replace(tmp, self._scry_path)
        self._scry_dirty = False

    # ---------- public ----------
    def get(self, grp_id: Optional[int]) -> Optional[Card]:
        if not grp_id:
            return None
        if grp_id in self._cache:
            return self._cache[grp_id]
        card = None
        if self._conn is not None:
            card = self._from_arena(grp_id)
        if card is None and self.use_scryfall:
            card = self._from_scryfall(grp_id)
        if card is not None:
            self._cache[grp_id] = card
        return card

    def rules_text(self, grp_id: Optional[int]) -> str:
        """The card's rules text from Arena's database, or "" if it can't be read.

        ``Cards.AbilityIds`` lists ``abilityId:textId`` pairs; older databases list bare
        ability ids, which ``Abilities.TextId`` resolves. Anything unexpected gives "".
        """
        if not grp_id or self._conn is None:
            return ""
        if grp_id in self._text_cache:
            return self._text_cache[grp_id]
        text = ""
        try:
            row = self._conn.execute("SELECT AbilityIds FROM Cards WHERE GrpId = ?", (grp_id,)).fetchone()
            parts = []
            for piece in str(row[0] if row and row[0] else "").split(","):
                piece = piece.strip()
                if not piece:
                    continue
                ab_id, _, text_id = piece.partition(":")
                if not text_id.isdigit():
                    r = self._conn.execute("SELECT TextId FROM Abilities WHERE Id = ?",
                                           (int(ab_id),)).fetchone() if ab_id.isdigit() else None
                    text_id = str(r[0]) if r and r[0] else ""
                if text_id.isdigit():
                    t = arena_text_symbols(self._loc(int(text_id)).strip())
                    if t and t not in parts:
                        parts.append(t)
            text = " / ".join(parts)
        except (sqlite3.Error, ValueError, TypeError):
            text = ""
        self._text_cache[grp_id] = text
        return text

    def name(self, grp_id: Optional[int]) -> str:
        card = self.get(grp_id)
        return card.name if card else f"#{grp_id}"

    def find_by_name(self, name: str) -> Optional[Card]:
        """Look a card up by its English name (front face). Needs Arena's card database."""
        if self._conn is None or not name:
            return None
        if self._by_name is None:
            self._by_name = {}
            rows = self._conn.execute(
                "SELECT c.GrpId, l.Loc FROM Cards c JOIN Localizations_enUS l ON l.LocId = c.TitleId "
                "WHERE c.IsToken = 0 ORDER BY c.GrpId")
            for grp_id, loc in rows:
                key = re.sub(r"<[^>]+>", "", loc or "").strip().lower()
                if key:
                    self._by_name.setdefault(key, grp_id)
        key = name.split(" // ")[0].strip().lower()
        grp_id = self._by_name.get(key)
        return self.get(grp_id) if grp_id else None


def find_arena_card_db(install_dir: Optional[str] = None) -> Optional[str]:
    """Return the newest Raw_CardDatabase_*.mtga under the Arena install, if any."""
    candidates = []
    dirs = [install_dir] if install_dir else []
    dirs += paths.arena_install_candidates()
    for d in dirs:
        if not d:
            continue
        candidates += glob.glob(os.path.join(d, "MTGA_Data", "Downloads", "Raw",
                                             "Raw_CardDatabase_*.mtga"))
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)
