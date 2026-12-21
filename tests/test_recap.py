import datetime as dt

from arena_stat_tracker.recap.build import day_period, recap, week_period, _rank_value
from arena_stat_tracker.recap.render import render
from arena_stat_tracker.shuffle.collect import Draw, GameRecord, Hand

LAND, SPELL = 9001, 9002
DECK = [LAND] * 24 + [SPELL] * 36


def _ms(y, m, d, h=20):
    return int(dt.datetime(y, m, d, h).timestamp() * 1000)


def _game(i, day, result, on_play=True, mull=0, rank="Gold 2"):
    hands = [Hand(cards=[LAND] * 3 + [SPELL] * 4, lands=3, mulligan=k) for k in range(mull + 1)]
    draws = [Draw(grp_id=LAND if k % 2 else SPELL, turn=k + 1, is_land=bool(k % 2), fair=True,
                  lib_size=53 - k, lib_lands=21 - k // 2, index=k + 1) for k in range(6)]
    return GameRecord(match_id=f"m{i}", game_number=1, started_ms=_ms(2026, 12, day, 18 + i % 4), event_id="Ladder",
                      best_of=1, on_play=on_play, result=result, match_result=result, deck=DECK, deck_lands=24,
                      hands=hands, bottomed=[SPELL] * mull, draws=draws, rank=rank)


def test_day_and_week_recap():
    games = [_game(0, 14, "win"), _game(1, 14, "win", on_play=False), _game(2, 14, "loss", mull=1, rank="Gold 1"),
             _game(3, 16, "loss"), _game(4, 1, "win")]
    s = recap(games, day_period(dt.date(2026, 12, 14)), lifetime=games)
    assert s["record"] == {"wins": 2, "losses": 1, "games": 3, "winrate": 2 / 3}
    assert s["mulligans"]["games"] == 1 and s["mulligans"]["record"]["losses"] == 1
    assert s["rank"]["start"] == "Gold 2" and s["rank"]["end"] == "Gold 1"
    assert s["headlines"][0].startswith("Went 2-1")
    w = recap(games, week_period(dt.date(2026, 12, 16)), lifetime=games)
    assert w["record"]["games"] == 4 and len(w["by_day"]) == 2
    text = render(w)
    assert "By day" in text and "Week of Dec 14" in text


def test_empty_period_and_rank_order():
    s = recap([], day_period(dt.date(2026, 12, 20)))
    assert s["record"]["games"] == 0
    assert "No finished games" in render(s)
    assert _rank_value("Gold 1") > _rank_value("Gold 4") > _rank_value("Silver 1")
    assert _rank_value("Mythic") > _rank_value("Diamond 1")


