"""Live draw numbers for the side panel: lands drawn vs. a fair shuffle, next-draw odds.

Works from the tracker's current game only (no extra parsing) and never calls anything.
"""

from __future__ import annotations

from typing import Callable, Optional

from . import stats

# A drift of this many lands from the fair expectation gets called out.
DRIFT = 1.5


def draw_stats(game, is_land: Callable[[int], Optional[bool]]) -> Optional[dict]:
    """Numbers for my library and draws in ``game`` (a logreader ``Game``), or None."""
    if not game.my_deck:
        return None
    me = game.my_seat
    kinds = [is_land(g) for g in game.my_deck]
    if None in kinds:
        return None
    deck_size, deck_lands = len(game.my_deck), sum(bool(k) for k in kinds)
    lib = game.zone_size(me, "Library")
    if lib <= 0:
        return None

    # Lands that are known to be outside the library: every card of mine I can see.
    out_lands = 0
    for o in game.objects.values():
        if o.owner != me or o.is_token or o.obj_type != "GameObjectType_Card" or not o.grp_id:
            continue
        zt = game.zone_type(o.zone_id)
        if zt in ("Library", "", "Limbo", "Pending"):
            continue
        land = is_land(o.grp_id)
        if land is None and o.card_types:
            land = "Land" in o.card_types
        out_lands += bool(land)
    lands_left = max(0, min(lib, deck_lands - out_lands))

    drawn = [e for e in game.events if e.kind == "draw" and e.seat == me and e.grp_id]
    lands_drawn = sum(1 for e in drawn if is_land(e.grp_id))
    n = len(drawn)
    # What the library held when I kept: today's library plus what I've drawn since.
    lib_at_keep = lib + n
    lands_at_keep = lands_left + lands_drawn
    share = lands_at_keep / lib_at_keep if lib_at_keep else 0.0
    expected = n * share
    diff = lands_drawn - expected
    if n and diff >= DRIFT:
        status = "flooding"
    elif n and diff <= -DRIFT:
        status = "land-light"
    else:
        status = "normal"
    # Probability of a draw this far from expected or further (fair shuffle).
    dist = stats.hypergeom_dist(lib_at_keep, lands_at_keep, n) if n else [1.0]
    if lands_drawn >= expected:
        tail = sum(dist[lands_drawn:])
    else:
        tail = sum(dist[:lands_drawn + 1])
    nonlands = lib - lands_left
    p_next = lands_left / lib
    p_two = 1 - (stats.comb(nonlands, 2) / stats.comb(lib, 2)) if lib >= 2 else p_next
    return {
        "deck_size": deck_size, "deck_lands": deck_lands,
        "library": lib, "lands_left": lands_left,
        "p_next_land": p_next, "p_land_in_two": p_two,
        "draws": n, "lands_drawn": lands_drawn, "expected_lands": expected,
        "status": status, "tail_p": min(1.0, tail),
        "last_draws": [e.name for e in drawn[-3:]],
    }
