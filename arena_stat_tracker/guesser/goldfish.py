"""Fetch the current Standard metagame from MTGGoldfish.

MTGGoldfish groups recent tournament and league decks (MTGO and paper) into archetypes and
shows each one's share of the meta. For each archetype we keep its representative list plus a
few recent decks, so the guesser can tell core cards from flex slots.

The pages are fetched politely (one request per second by default) and only when you ask for
an update or the cache is old. Personal use only.
"""

from __future__ import annotations

import html
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Optional

from .meta import Archetype, Decklist, Meta, parse_decklist

BASE = "https://www.mtggoldfish.com"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36 arena_stat_tracker/0.2")

_COLOR_WORDS = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
_TILE_SPLIT = re.compile(r"""<div class=['"]archetype-tile['"]""")
_HREF = re.compile(r"""href=['"](/archetype/[^'"#?]+)""")
_TITLE = re.compile(r"""archetype-tile-title['"][^>]*>.*?<a [^>]*>([^<]+)</a>""", re.S)
_SHARE = re.compile(r"""META%.*?archetype-tile-statistic-value['"]>\s*([\d.]+)\s*%""", re.S)
_COUNT = re.compile(r"""value-extra-data['"]>\s*\((\d+)\)""")
_COLORS = re.compile(r"""aria-label=['"]colors:\s*([a-z ]*)['"]""")
_LI = re.compile(r"<li>([^<]+)</li>")
_DECK_INPUT = (re.compile(r'''name="deck_input\[deck\]"[^>]*?value="([^"]*)"''', re.S),
               re.compile(r"""name='deck_input\[deck\]'[^>]*?value='([^']*)'""", re.S))
_DECK_LINK = re.compile(r"""href=['"]/deck/(\d+)#paper['"]""")


class FetchError(RuntimeError):
    pass


class Http:
    def __init__(self, delay: float = 1.0, timeout: float = 30.0,
                 opener: Optional[Callable[[str], str]] = None) -> None:
        self.delay = delay
        self.timeout = timeout
        self._last = 0.0
        self._opener = opener   # tests inject a fake

    def get(self, path: str) -> str:
        url = path if path.startswith("http") else BASE + path
        if self._opener:
            return self._opener(url)
        wait = self.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise FetchError(f"{url}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise FetchError(f"{url}: {exc}") from exc


def parse_metagame(page: str) -> list[Archetype]:
    out: list[Archetype] = []
    seen: set[str] = set()
    for chunk in _TILE_SPLIT.split(page)[1:]:
        href = _HREF.search(chunk)
        title = _TITLE.search(chunk)
        share = _SHARE.search(chunk)
        if not (href and title and share):
            continue
        url = href.group(1)
        if url in seen:
            continue
        seen.add(url)
        count = _COUNT.search(chunk)
        colors = _COLORS.search(chunk)
        stats_at = chunk.find("archetype-tile-statistics")
        key_cards = [html.unescape(x).strip() for x in _LI.findall(chunk[:stats_at if stats_at > 0 else None])]
        out.append(Archetype(
            name=html.unescape(title.group(1)).strip(),
            meta_share=float(share.group(1)) / 100.0,
            url=url,
            count=int(count.group(1)) if count else 0,
            colors="".join(_COLOR_WORDS.get(w, "") for w in (colors.group(1).split() if colors else [])),
            key_cards=key_cards,
        ))
    return out


def parse_archetype_page(page: str) -> tuple[Optional[Decklist], list[str]]:
    """The archetype's representative list, and ids of recent decks in it (newest first)."""
    deck = None
    for rx in _DECK_INPUT:
        m = rx.search(page)
        if m:
            deck = parse_decklist(html.unescape(m.group(1)))
            deck.source_id = "archetype"
            break
    ids: list[str] = []
    for d in _DECK_LINK.findall(page):
        if d not in ids:
            ids.append(d)
    return deck, ids


def fetch_meta(fmt: str = "standard", max_archetypes: int = 40, min_share: float = 0.003,
               decks_per_archetype: int = 2, http: Optional[Http] = None,
               log: Callable[[str], None] = lambda s: None) -> Meta:
    http = http or Http()
    page = http.get(f"/metagame/{fmt}/full")
    archetypes = parse_metagame(page)
    if not archetypes:
        raise FetchError("MTGGoldfish's metagame page had no archetypes (the page layout may have changed)")
    archetypes.sort(key=lambda a: -a.meta_share)
    keep = [a for a in archetypes if a.meta_share >= min_share][:max_archetypes]
    log(f"{len(archetypes)} archetypes listed; fetching lists for {len(keep)}")
    for i, a in enumerate(keep, 1):
        try:
            rep, ids = parse_archetype_page(http.get(a.url))
        except FetchError as exc:
            log(f"  skip {a.name}: {exc}")
            continue
        if rep and rep.main:
            a.decks.append(rep)
        for deck_id in ids[:decks_per_archetype]:
            try:
                d = parse_decklist(http.get(f"/deck/download/{deck_id}"))
            except FetchError as exc:
                log(f"  deck {deck_id}: {exc}")
                continue
            if d.main:
                d.source_id = deck_id
                a.decks.append(d)
        log(f"  [{i}/{len(keep)}] {a.name}: {a.meta_share:.1%}, {len(a.decks)} list(s)")
    keep = [a for a in keep if a.decks]
    return Meta(archetypes=keep, source="mtggoldfish", fmt=fmt,
                fetched_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
