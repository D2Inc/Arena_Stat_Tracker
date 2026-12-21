import json
import os

import pytest

from arena_stat_tracker.cards import CardDB, arena_mana_to_braces
from arena_stat_tracker.logreader import LogParser, Tracker, replay
from arena_stat_tracker.logreader.archive import archive_log, session_stamp
from arena_stat_tracker.logreader.parser import CLIENT_TO_GRE, GRE_TO_CLIENT, MATCH_ROOM
from arena_stat_tracker.logreader.report import board_text, game_snapshot, match_review_text

from synthetic_log import build


class FakeCards(CardDB):
    NAMES = {1001: "Grizzly Bears", 2001: "Forest", 3001: "Mountain", 3002: "Shock"}

    def __init__(self):
        super().__init__(None, use_scryfall=False)

    def name(self, grp_id):
        return self.NAMES.get(grp_id, f"#{grp_id}")


def run(lines, cards=None):
    t = Tracker(cards or FakeCards())
    p = LogParser()
    for line in lines:
        for ev in p.feed(line):
            t.feed(ev)
    return t, p


def test_parser_handles_single_and_multiline_json():
    _, p = run(build())
    assert p.bad_payloads == 0
    kinds = [ev.kind for ev in LogParser().parse_lines(build())]
    assert kinds.count(MATCH_ROOM) == 2
    assert CLIENT_TO_GRE in kinds
    assert kinds.count(GRE_TO_CLIENT) == 7


def test_match_and_game_rebuilt():
    t, _ = run(build())
    assert len(t.matches) == 1
    m = t.matches[0]
    assert m.event_id == "Play" and not m.is_ranked
    assert m.opponent.name == "Villain"
    assert m.outcome == "win"
    g = m.games[0]
    assert g.my_seat == 1 and g.over and g.outcome == "win" and g.result_reason == "Concede"
    assert g.players[1].life == 18 and g.players[2].life == 0
    assert g.players[1].mulligans == 1
    assert g.starting_player == 2
    assert g.my_deck.count(1001) == 4
    assert t.install_dir == "C:/Arena" and t.detailed_logs is True


def test_opponent_cards_seen_and_hidden_info_respected():
    t, _ = run(build())
    g = t.current_game
    seen = {s.name: s for s in g.opponent_seen.values()}
    assert set(seen) == {"Mountain", "Shock"}
    assert seen["Shock"].copies == 1          # 302 -> 320 -> 321 is one physical card
    assert seen["Mountain"].first_turn == 1
    # Opponent hand cards (303) were never revealed.
    assert g.zone_size(2, "Hand") == 1


def test_events_and_dedupe_of_queued_state():
    t, _ = run(build())
    g = t.current_game
    texts = [e.text() for e in g.events]
    assert "T1 P2 land Mountain" in texts
    assert "T2 P1 cast Grizzly Bears" in texts
    assert sum(1 for e in g.events if e.kind == "life") == 1


def test_snapshot_and_text():
    t, _ = run(build())
    m, g = t.matches[0], t.current_game
    snap = game_snapshot(m, g, FakeCards())
    json.dumps(snap)  # serialisable
    assert snap["me"]["battlefield"][1]["name"] == "Grizzly Bears"
    assert snap["me"]["battlefield"][1]["tapped"] is True
    assert snap["opponent"]["graveyard"] == ["Shock"]
    assert "Grizzly Bears 2/2 (T)" in board_text(snap)
    review = match_review_text(m, FakeCards(), show_events=True)
    assert "WIN" in review and "Villain" in review and "Shock" in review


def test_mana_cost_conversion():
    assert arena_mana_to_braces("o2oGoG") == "{2}{G}{G}"
    assert arena_mana_to_braces("o1o(R/G)") == "{1}{R/G}"
    assert arena_mana_to_braces("") == ""


def test_archive_and_replay(tmp_path):
    log = tmp_path / "Player.log"
    log.write_text("".join(build()), encoding="utf-8")
    assert session_stamp(str(log)) == "2027-01-02_185900"
    dest = archive_log(str(log), str(tmp_path / "arch"))
    assert dest and os.path.basename(dest) == "Player_2027-01-02_185900.log"
    assert archive_log(str(log), str(tmp_path / "arch")) is None  # unchanged: skipped
    t = replay(dest, FakeCards())
    assert t.matches[0].outcome == "win"


REAL_LOG = os.environ.get("ARENA_STATS_TEST_LOG")
REAL_DB = os.environ.get("ARENA_STATS_TEST_CARD_DB")


@pytest.mark.skipif(not REAL_LOG, reason="set ARENA_STATS_TEST_LOG to a real Player.log")
def test_real_log_smoke():
    cards = CardDB(REAL_DB, use_scryfall=False) if REAL_DB else None
    t = replay(REAL_LOG, cards)
    games = [g for m in t.matches for g in m.games]
    assert games, "no games found"
    for m in t.matches:
        for g in m.games:
            for z in g.zones.values():
                if z.zone_type == "Battlefield":
                    assert all(i in g.objects for i in z.object_ids)


def test_dashboard_render():
    from arena_stat_tracker.logreader.dashboard import Style, render
    t, _ = run(build())
    m, g = t.matches[0], t.current_game
    snap = game_snapshot(m, g, FakeCards())
    snap["opponent"]["battlefield"].append({"name": "Mountain", "types": ["Land"], "tapped": True})
    guess = {"archetypes": [{"name": "Mono-Red Aggro", "probability": 0.9, "colors": "R"}],
             "other_probability": 0.1, "likely_unseen": [{"name": "Hired Claw"}]}
    text = render(snap, guess, ["note one"], "40 archetypes", width=80)
    assert "Turn 3" in text and "OPPONENT'S TURN" in text
    assert "Lands   1/2 untapped · Mountain x2" in text
    assert "Grizzly Bears 2/2 (tapped)" in text
    assert "90%" in text and "Mono-Red Aggro" in text and "Hired Claw" in text
    assert "Opp resolve Shock" in text and "note one" in text
    colored = render(snap, guess, [], "", Style(True), width=80)
    assert "\x1b[" in colored
    assert "waiting for a game" in render({"in_game": False}, None, [], "", width=80)


def test_write_json_survives_locked_snapshot(tmp_path, monkeypatch):
    """The panel reading live_state.json must not crash the watcher (Windows WinError 5)."""
    import json
    import os
    from arena_stat_tracker.logreader import cli

    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) < 3:
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli.os, "replace", flaky)
    path = tmp_path / "live_state.json"
    cli._write_json(str(path), {"turn": 3})
    assert json.loads(path.read_text(encoding="utf-8")) == {"turn": 3}

    def locked(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(cli.os, "replace", locked)
    cli._write_json(str(path), {"turn": 4})  # gives up quietly
    assert json.loads(path.read_text(encoding="utf-8")) == {"turn": 3}
