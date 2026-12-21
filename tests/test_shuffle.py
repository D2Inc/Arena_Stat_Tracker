import json
import random

from arena_stat_tracker.logreader.parser import LogParser
from arena_stat_tracker.shuffle import stats
from arena_stat_tracker.shuffle.analyze import analyze
from arena_stat_tracker.shuffle.collect import (Draw, GameRecord, Hand, ShuffleTracker, add_streaks,
                                    records_from_tracker, replay_library)
from tests.synthetic_log import ME, OPP, PLAYERS, ann, card, gre, gsm, hdr, zone

LAND, SPELL, SPELL2 = 9001, 9002, 9003
DECK = [LAND] * 24 + [SPELL] * 32 + [SPELL2] * 4


# ---------------- stats ----------------
def test_distributions_sum_to_one():
    assert abs(sum(stats.hypergeom_dist(60, 24, 7)) - 1) < 1e-12
    sm = stats.smoothed_opener_dist(60, 24, 7)
    assert abs(sum(sm) - 1) < 1e-12
    plain = stats.hypergeom_dist(60, 24, 7)
    # Smoothing makes 2-4 land hands more common and extremes rarer.
    assert sum(sm[2:5]) > sum(plain[2:5])
    assert sm[0] < plain[0] and sm[6] < plain[6]


def test_chi2_and_normal():
    assert abs(stats.chi2_sf(3.841, 1) - 0.05) < 1e-3
    assert abs(stats.chi2_sf(18.307, 10) - 0.05) < 1e-3
    assert abs(stats.two_sided_p(1.96) - 0.05) < 1e-3
    assert 700 < stats.needed_trials(0.4, 0.05) < 800


# ---------------- log collection ----------------
def _zones(hand, lib, bf=()):
    return [zone(28, "Battlefield", 0, list(bf)), zone(27, "Stack", 0, []),
            zone(31, "Hand", ME, list(hand), "Visibility_Private"),
            zone(32, "Library", ME, list(lib), "Visibility_Hidden"),
            zone(33, "Graveyard", ME, []),
            zone(35, "Hand", OPP, [301], "Visibility_Private"),
            zone(36, "Library", OPP, list(range(500, 550)), "Visibility_Hidden")]


def _hand_objs(ids, grps):
    return [card(i, g, 31, ME, ("Land",) if g == LAND else ("Creature",), "Visibility_Private")
            for i, g in zip(ids, grps)]


def _build_log():
    info = {"matchID": "m-1", "gameNumber": 1, "stage": "GameStage_Start"}
    room = {"matchGameRoomStateChangedEvent": {"gameRoomInfo": {"gameRoomConfig": {"matchId": "m-1",
            "reservedPlayers": [{"userId": "U1", "playerName": "Me", "systemSeatId": 1, "teamId": 1, "eventId": "Ladder"},
                                {"userId": "U2", "playerName": "Opp", "systemSeatId": 2, "teamId": 2, "eventId": "Ladder"}]}}}}
    L = [hdr("MatchGameRoomStateChangedEvent"), json.dumps(room)]
    L += [hdr("GreToClientEvent"), gre({"type": "GREMessageType_ConnectResp", "systemSeatIds": [ME],
                                        "connectResp": {"deckMessage": {"deckCards": DECK}}})]
    hand1 = [LAND] * 6 + [SPELL]
    ids1 = list(range(101, 108))
    lib = list(range(400, 453))
    L += [hdr("GreToClientEvent"), gre(gsm(1, {"gameInfo": info, "players": PLAYERS,
        "turnInfo": {"turnNumber": 0}, "zones": _zones(ids1, lib),
        "gameObjects": _hand_objs(ids1, hand1)}, "GameStateType_Full"),
        {"type": "GREMessageType_MulliganReq", "systemSeatIds": [ME], "gameStateId": 1,
         "mulliganReq": {"mulliganType": "MulliganType_London"}})]
    # Mulligan: new hand of 7.
    hand2 = [LAND] * 3 + [SPELL] * 3 + [SPELL2]
    ids2 = list(range(111, 118))
    L += [hdr("GreToClientEvent"), gre(gsm(2, {"zones": _zones(ids2, lib),
        "gameObjects": _hand_objs(ids2, hand2), "diffDeletedInstanceIds": ids1}),
        {"type": "GREMessageType_MulliganReq", "systemSeatIds": [ME], "gameStateId": 2,
         "mulliganReq": {"mulliganType": "MulliganType_London", "mulliganCount": 1}})]
    # Put SPELL2 (117) on the bottom: becomes hidden library object 160.
    L += [hdr("GreToClientEvent"), gre(gsm(3, {"zones": _zones(ids2[:6], lib + [160]),
        "diffDeletedInstanceIds": [117],
        "annotations": [ann(1, "ObjectIdChanged", [117], orig_id=117, new_id=160),
                        ann(2, "ZoneTransfer", [160], zone_src=31, zone_dest=32, category="Put")]}))]
    # Turn 2: draw a land (instance 200).
    L += [hdr("GreToClientEvent"), gre(gsm(4, {"gameInfo": {**info, "stage": "GameStage_Play"},
        "turnInfo": {"turnNumber": 2, "activePlayer": 1, "phase": "Phase_Beginning", "step": "Step_Draw"},
        "zones": _zones(ids2[:6] + [200], lib[1:] + [160]),
        "gameObjects": [card(200, LAND, 31, ME, ("Land",), "Visibility_Private")],
        "annotations": [ann(3, "ObjectIdChanged", [400], orig_id=400, new_id=200),
                        ann(4, "ZoneTransfer", [200], zone_src=32, zone_dest=31, category="Draw")]}))]
    # Scry: next draw doesn't count.
    L += [hdr("GreToClientEvent"), gre(gsm(5, {
        "annotations": [ann(5, "Scry", [401], ME)]}))]
    L += [hdr("GreToClientEvent"), gre(gsm(6, {
        "turnInfo": {"turnNumber": 4, "activePlayer": 1, "phase": "Phase_Beginning", "step": "Step_Draw"},
        "zones": _zones(ids2[:6] + [200, 201], lib[2:] + [160]),
        "gameObjects": [card(201, SPELL, 31, ME, ("Creature",), "Visibility_Private")],
        "annotations": [ann(6, "ZoneTransfer", [201], zone_src=32, zone_dest=31, category="Draw")]}))]
    # A shuffle makes it random again.
    L += [hdr("GreToClientEvent"), gre(gsm(7, {"annotations": [ann(7, "Shuffle", [ME], ME)]}))]
    L += [hdr("GreToClientEvent"), gre(gsm(8, {
        "turnInfo": {"turnNumber": 6, "activePlayer": 1, "phase": "Phase_Beginning", "step": "Step_Draw"},
        "zones": _zones(ids2[:6] + [200, 201, 202], lib[3:] + [160]),
        "gameObjects": [card(202, SPELL2, 31, ME, ("Creature",), "Visibility_Private")],
        "annotations": [ann(8, "ZoneTransfer", [202], zone_src=32, zone_dest=31, category="Draw")]}))]
    L += [hdr("GreToClientEvent"), gre(gsm(9, {"gameInfo": {**info, "stage": "GameStage_GameOver",
        "results": [{"scope": "MatchScope_Game", "result": "ResultType_WinLoss", "winningTeamId": 2}]}}))]
    return [l + "\n" for l in L]


def test_collects_hands_bottom_and_draws():
    t = ShuffleTracker(None)
    for ev in LogParser().parse_lines(_build_log()):
        t.feed(ev)
    recs = records_from_tracker(t, None)
    assert len(recs) == 1
    r = recs[0]
    assert r.deck_lands == 24 and r.best_of == 1 and r.ranked
    assert [h.lands for h in r.hands] == [6, 3]
    assert r.mulligans == 1 and r.bottomed == [SPELL2] and r.bottomed_lands == 0
    assert [d.grp_id for d in r.draws] == [LAND, SPELL, SPELL2]
    assert [d.fair for d in r.draws] == [True, False, True]
    first = r.draws[0]
    assert first.lib_size == 53 and first.lib_lands == 21
    assert r.result == "loss"


def test_replay_marks_unknown_cards():
    draws, notes = replay_library(DECK, [LAND] * 7, [], [("draw", 12345, 2)],
                                  lambda g: g == LAND)
    assert draws[0].fair is False and notes


# ---------------- analysis on simulated games ----------------
def _simulate(n_matches, rig=None, seed=1):
    rng = random.Random(seed)
    recs = []
    for i in range(n_matches):
        lib = DECK[:]
        rng.shuffle(lib)
        hand, lib = lib[:7], lib[7:]
        r = GameRecord(f"m{i:04d}", 1, i, "Ladder", 3, True, "", "", DECK[:], deck_lands=24)
        r.hands = [Hand(hand, hand.count(LAND), 0)]
        r.library_log = []
        recs.append((r, lib))
    # Results: fair coin.
    for r, _ in recs:
        r.result = r.match_result = rng.choice(["win", "loss"])
    add_streaks([r for r, _ in recs])
    out = []
    for r, lib in recs:
        if rig and rig(r):
            # Rigged: push lands to the top of the library.
            lands = [c for c in lib if c == LAND]
            spells = [c for c in lib if c != LAND]
            lib = lands[:6] + spells[:4] + lands[6:] + spells[4:]
        size, lands = len(lib), lib.count(LAND)
        for k, c in enumerate(lib[:10]):
            r.draws.append(Draw(c, k + 2, c == LAND, True, size, lands, k + 1))
            r.library_log.append(["draw", c, k + 2])
            size -= 1
            lands -= c == LAND
        out.append(r)
    return out


def test_fair_games_look_fair():
    a = analyze(_simulate(400))
    flagged = [c.key for c in a.overall if c.enough and c.p < 0.001]
    assert not flagged
    assert a.games == 400


def test_rigged_streak_games_are_caught():
    a = analyze(_simulate(600, rig=lambda r: r.win_streak_in >= 1))
    by = {c.key: c for c in a.by_bucket["after 1-2 wins in a row"]}
    assert by["draw_lands_early"].p < 0.001
    assert by["flood"].p < 0.001
    calm = {c.key: c for c in a.by_bucket["after a loss / first match"]}
    assert calm["draw_lands_early"].p > 0.001


def test_report_renders():
    from arena_stat_tracker.shuffle.report import render
    text = render(analyze(_simulate(50)))
    assert "Short answer" in text and "After win streaks" in text


# ---------------- live panel numbers ----------------
def test_live_draw_stats_from_log():
    from arena_stat_tracker.logreader.state import Tracker
    from arena_stat_tracker.shuffle.live import draw_stats
    t = Tracker(None)
    for ev in LogParser().parse_lines(_build_log()):
        t.feed(ev)
    g = t.current_game
    d = draw_stats(g, lambda grp: grp == LAND)
    assert d["draws"] == 3 and d["lands_drawn"] == 1
    assert d["library"] == g.zone_size(ME, "Library")
    assert 0 < d["p_next_land"] < 1 and d["p_land_in_two"] >= d["p_next_land"]


def test_history_survives_and_merges(tmp_path):
    from arena_stat_tracker.shuffle.collect import collect, load_records, save_records
    old = _simulate(5)
    save_records(old, str(tmp_path / "g.json"))
    hist = load_records(str(tmp_path / "g.json"))
    log = tmp_path / "Player.log"
    log.write_text("".join(_build_log()))
    recs = collect([str(log)], None, history=hist)
    assert len(recs) == 6                     # 5 old + 1 from the log
    again = collect([str(log)], None, history=recs)
    assert len(again) == 6                    # no duplicates


def test_merge_fills_in_match_result():
    from copy import deepcopy
    from arena_stat_tracker.shuffle.collect import merge_records
    done = _simulate(1)[0]
    assert done.match_result in ("win", "loss")
    early = deepcopy(done)
    early.match_result = "unfinished"         # saved at game over, before the match ended
    for a, b in ((early, done), (done, early)):
        recs = merge_records([deepcopy(a)], [deepcopy(b)])
        assert [r.match_result for r in recs] == [done.match_result]
    fuller = deepcopy(early)                  # the fuller copy wins but keeps the known result
    fuller.draws.append(deepcopy(done.draws[-1]))
    for a, b in ((fuller, done), (done, fuller)):
        recs = merge_records([deepcopy(a)], [deepcopy(b)])
        assert len(recs[0].draws) == len(fuller.draws)
        assert recs[0].match_result == done.match_result


def test_previous_log_added_once(tmp_path):
    from arena_stat_tracker.shuffle.collect import add_log_to_history, load_records
    log, hist = tmp_path / "Player-prev.log", str(tmp_path / "games.json")
    assert add_log_to_history(str(log), None, hist) == 0      # no such log
    log.write_text("".join(_build_log()))
    assert add_log_to_history(str(log), None, hist) == 1
    assert add_log_to_history(str(log), None, hist) == 0
    assert len(load_records(hist)) == 1


def test_save_retries_when_file_is_busy(tmp_path, monkeypatch):
    from arena_stat_tracker.shuffle import collect as c
    real, calls = c.os.replace, []

    def busy_once(a, b):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("in use")
        real(a, b)

    monkeypatch.setattr(c.os, "replace", busy_once)
    monkeypatch.setattr(c.time, "sleep", lambda s: None)
    c.save_records(_simulate(1), str(tmp_path / "g.json"))
    assert len(calls) == 2 and len(c.load_records(str(tmp_path / "g.json"))) == 1


def test_gz_logs_read(tmp_path):
    import gzip
    from arena_stat_tracker.shuffle.collect import collect
    p = tmp_path / "Player_x.log.gz"
    with gzip.open(p, "wt") as fh:
        fh.write("".join(_build_log()))
    assert len(collect([str(p)], None)) == 1


def test_scan_and_play_draw():
    a = analyze(_simulate(300), hot=3)
    assert [b[0] for b in a.buckets][-1] == "after 3+ wins in a row"
    assert a.scan["cutoffs"] and a.scan["cutoffs"][0]["k"] == 1
    assert a.play_draw[0]["games"] == 300     # simulated games are all on the play
    from arena_stat_tracker.shuffle.report import render
    text = render(a)
    assert "Is 3 the right streak" in text and "Going first vs. second" in text


# ---------------- flood / screw / odd tally ----------------
def test_game_flags_and_tally():
    from arena_stat_tracker.shuffle.analyze import game_flags, tally
    fair = _simulate(300)
    t = tally(fair)
    assert t["games"] == 300
    for key in ("flood", "screw", "odd"):
        assert t[key]["judged"] > 200
        assert abs(t[key]["count"] - t[key]["expected"]) < 4 * max(3, t[key]["expected"]) ** 0.5
    # An all-land opening hand is odd and leads to a flood with all-land draws.
    r = fair[0]
    r.hands = [Hand([LAND] * 7, 7, 0)]
    for d in r.draws[:6]:
        d.is_land = True
    f = game_flags(r)
    assert f["odd"] and f["flood"] and not f["screw"] and 0 < f["p_odd"] < 0.3


def test_tally_skips_unfinished_and_flags_rigging():
    from arena_stat_tracker.shuffle.analyze import tally
    recs = _simulate(200, rig=lambda r: True)
    recs[0].result = "unfinished"
    t = tally(recs)
    assert t["games"] == 199
    assert t["flood"]["count"] > 2 * t["flood"]["expected"] and t["flood"]["p"] < 0.01


def test_by_deck_groups_and_play_first():
    from arena_stat_tracker.shuffle import bydeck
    from arena_stat_tracker.shuffle.collect import Draw, GameRecord, Hand

    def game(mid, on_play, won):
        deck = [1] * 24 + [2] * 36
        return GameRecord(match_id=mid, game_number=1, started_ms=0, event_id="Ladder", best_of=1,
                          on_play=on_play, result="win" if won else "loss",
                          match_result="win" if won else "loss", deck=deck, deck_lands=24,
                          hands=[Hand(cards=[1, 1, 1, 2, 2, 2, 2], lands=3)],
                          draws=[Draw(grp_id=1, turn=t, is_land=t % 2 == 0, fair=True, lib_size=53 - t,
                                      lib_lands=21, index=t) for t in range(1, 6)])

    recs = [game(f"m{i}", i % 2 == 0, i % 3 == 0) for i in range(12)]
    labels = {f"m{i}": ("Burn" if i < 6 else "Hydra", "Lifegain" if i % 2 else "Control") for i in range(12)}
    res = bydeck.by_deck(recs, labels)
    assert res["labelled_games"] == 12
    assert {r["group"] for r in res["mine"]["rows"]} == {"Burn", "Hydra"}
    assert sum(r["matches"] for r in res["play_first"]) == 12
    assert res["matchups"]["matches"] == 12 and res["matchups"]["p"] is not None
    assert bydeck.binom_two_sided(5, 10) == 1.0
    assert abs(bydeck.binom_two_sided(0, 10) - 2 / 1024) < 1e-12
    text = "\n".join(bydeck.render(res))
    assert "Going first" in text and "Opponents I got" in text


def test_opening_hands_win_vs_loss():
    from types import SimpleNamespace
    from arena_stat_tracker.shuffle import hands
    from arena_stat_tracker.shuffle.collect import GameRecord, Hand

    db = {1: SimpleNamespace(types=["Land"], mana_cost=""), 2: SimpleNamespace(types=["Creature"], mana_cost="{1}{G}"),
          3: SimpleNamespace(types=["Creature"], mana_cost="{3}{G}{G}"), 4: SimpleNamespace(types=["Instant"], mana_cost="{X}{R}")}

    def game(cards, won, bottomed=()):
        return GameRecord(match_id=str(id(cards)), game_number=1, started_ms=0, event_id="Ladder", best_of=1,
                          on_play=True, result="win" if won else "loss", match_result="", deck=[],
                          hands=[Hand(cards=cards, lands=-1)], bottomed=list(bottomed))

    recs = [game([1, 1, 1, 2, 2, 3, 3], True) for _ in range(5)] + [game([1, 2, 3, 3, 3, 3, 4], False)] \
        + [game([1, 1, 2, 2, 3, 3, 3], False, bottomed=[3])]
    res = hands.analyze(recs, db.get)
    assert res["games"] == 7
    assert hands.mana_value("{X}{R}") == 1 and hands.mana_value("{2}{G}{G}") == 4
    assert res["best"]["hand"] == "7 cards: 3 lands, 2 cheap spells" and res["best"]["wins"] == 5
    assert any(s["hand"] == "6 cards" and s["games"] == 1 for s in res["by_size"])
    assert "Best hand so far" in "\n".join(hands.render(res))


def test_rank_from_log_and_more_splits():
    from types import SimpleNamespace
    from arena_stat_tracker.logreader.parser import LogParser
    from arena_stat_tracker.shuffle import bydeck
    from arena_stat_tracker.shuffle.collect import GameRecord, ShuffleTracker, rank_label

    lines = ["[UnityCrossThreadLogger]12/11/2026 11:02:10 PM",
             "<== RankGetCombinedRankInfo(44240030-c477)",
             '{"constructedSeasonOrdinal":95,"constructedClass":"Gold","constructedLevel":4,"limitedLevel":4}']
    evs = list(LogParser().parse_lines(lines))
    assert evs and evs[0].label == "RankGetCombinedRankInfo"
    t = ShuffleTracker()
    t.feed(evs[0])
    assert t.rank == "Gold 4"
    assert rank_label({"constructedClass": "Mythic", "constructedLevel": 0}) == "Mythic"
    assert rank_label({"constructedClass": "Unranked"}) == ""

    db = {1: SimpleNamespace(types=["Land"], mana_cost=""), 2: SimpleNamespace(types=["Creature"], mana_cost="{1}{W}"),
          3: SimpleNamespace(types=["Creature"], mana_cost="{1}{B}"), 4: SimpleNamespace(types=["Instant"], mana_cost="{G/U}")}
    assert bydeck.deck_colors([1] * 24 + [2] * 32 + [3] * 4, db.get) == "Mono-White"   # 4 of 36 is a splash face
    assert bydeck.deck_colors([1] * 24 + [2] * 20 + [3] * 16, db.get) == "WB"
    assert bydeck.deck_colors([1] * 24 + [4] * 36, db.get) == "UG"
    assert bydeck.deck_colors([1, 99], db.get) == ""

    recs = [GameRecord(match_id=f"m{i}", game_number=1, started_ms=1765584000000 + i * 3600_000, event_id="Ladder",
                       best_of=1, on_play=True, result="win", match_result="win", deck=[1] * 24 + [2] * 36,
                       rank="Gold 4" if i < 5 else "") for i in range(8)]
    more = bydeck.more_splits(recs, db.get)
    assert {r["group"] for r in more["rank"]["rows"]} == {"Gold", "Other (fewer than 5 games)"}
    assert more["colors"]["rows"][0]["group"] == "Mono-White"
    assert "Colours of my deck" in "\n".join(bydeck.render_more(more))
