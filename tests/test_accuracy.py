import json

from arena_stat_tracker.accuracy.collect import (AccuracyGame, AccuracyTracker, DecisionRecord, games_from_tracker,
                                     load_games, save_games)
from arena_stat_tracker.accuracy.grade import advice_correct, compare, grade_advice, grade_guesses, mentions
from arena_stat_tracker.accuracy.journal import AdviceJournal, load_journal
from arena_stat_tracker.accuracy.report import render, summarize
from arena_stat_tracker.guesser import Guesser
from arena_stat_tracker.guesser.guess import OTHER
from arena_stat_tracker.logreader import LogParser
from arena_stat_tracker.logreader.report import tracker_snapshot

from synthetic_log import ME, MATCH, card, gre, gsm, hdr
from helpers import _game_lines
from test_guesser import META
from test_logreader import FakeCards


def _client(body):
    return json.dumps({"requestId": 10, "clientToMatchServiceMessageType":
                       "ClientToMatchServiceMessageType_ClientToGREMessage", "payload": body})


def _feed(t, lines):
    p = LogParser()
    for line in lines:
        for ev in p.feed(line):
            t.feed(ev)


def _lines_with_answers():
    lines = _game_lines()        # ends with Arena asking me to act (msgId 50) on turn 2
    lines += [hdr("ClientToGremessage", "ME", "Match") + "\n",
              _client({"type": "ClientMessageType_PerformActionResp", "respId": 50,
                       "performActionResp": {"actions": [{"actionType": "ActionType_Cast", "grpId": 1001,
                                                          "instanceId": 102}]}}) + "\n"]
    # Attack prompt, sent twice in the same step, then the bear is attacking.
    for msg_id, state in ((60, 10), (61, 11)):
        lines += [hdr("GreToClientEvent") + "\n", gre(
            gsm(state, {"turnInfo": {"turnNumber": 2, "activePlayer": 1, "phase": "Phase_Combat",
                                     "step": "Step_DeclareAttack"}}),
            {"type": "GREMessageType_DeclareAttackersReq", "systemSeatIds": [ME], "msgId": msg_id,
             "gameStateId": state, "declareAttackersReq": {"attackers": [{"attackerInstanceId": 112}]}}) + "\n"]
    lines += [hdr("GreToClientEvent") + "\n", gre(gsm(12, {
        "gameObjects": [card(112, 1001, 28, ME, ("Creature",), attackState="AttackState_Attacking")]})) + "\n"]
    return lines


def _tracked():
    t = AccuracyTracker(FakeCards())
    _feed(t, _lines_with_answers())
    return t


def test_decisions_and_choices_from_log():
    t = _tracked()
    games = games_from_tracker(t)
    assert len(games) == 1
    g = games[0]
    kinds = [(d.kind, d.choice_type, d.choice_names) for d in g.decisions]
    assert ("actions", "Cast", ["Grizzly Bears"]) in kinds
    attacks = [d for d in g.decisions if d.kind == "attack"]
    assert len(attacks) == 1 and attacks[0].msg_ids == [60, 61]
    assert attacks[0].choice_type == "Attack" and attacks[0].choice_names == ["Grizzly Bears"]
    # Opponent's cards by turn: the Mountain from turn 1.
    assert g.seen_by_turn["1"] == {"Mountain": 1}
    assert g.final_seen == {"Mountain": 1} and g.seen_through(0) == {}


def _dec(kind, ctype, names=(), options=()):
    return DecisionRecord(1, kind, 3, "Main1", True, list(options), ctype, list(names), [1])


def test_compare_wording():
    cast = _dec("actions", "Cast", ["Grizzly Bears"], ["Cast:Grizzly Bears", "Cast:Shock", "Pass"])
    assert compare("Cast Grizzly Bears", cast) == "followed"
    assert compare("Play Forest, then cast Grizzly Bears", cast) == "followed"
    assert compare("Cast Shock on their creature", cast) == "different"
    assert compare("Pass", cast) == "different"
    assert compare("Be aggressive", cast) == "unclear"
    passed = _dec("actions", "Pass", [], ["Cast:Grizzly Bears", "Pass"])
    assert compare("Pass and hold up mana", passed) == "followed"
    assert compare("Cast Grizzly Bears", passed) == "different"
    mull = _dec("mulligan", "Keep")
    assert compare("Keep", mull) == "followed" and compare("Mulligan", mull) == "different"
    atk = _dec("attack", "Attack", ["Grizzly Bears"], ["Attacker:Grizzly Bears", "Attacker:Hired Claw"])
    assert compare("Attack with Grizzly Bears", atk) == "followed"
    assert compare("Attack with everything", atk) == "different"
    assert compare("No attack", atk) == "different"
    none = _dec("attack", "No attack", [], ["Attacker:Grizzly Bears"])
    assert compare("No attack, keep it back to block", none) == "followed"
    assert mentions("Cast Kellan to make a token", "Kellan, the Fae-Blooded // Birthright Boon")
    assert not mentions("Cast Shockwave", "Shock")


def test_journal_and_advice_grading(tmp_path):
    t = _tracked()
    games = games_from_tracker(t)
    path = str(tmp_path / "advice.jsonl")
    j = AdviceJournal(path)
    snap = {"match_id": MATCH, "game_number": 1, "event_id": "Play",
            "decision": {"msg_id": 50, "options": [{"name": "Grizzly Bears"}]}}
    adv = {"status": "ready", "key": "k1", "match_id": MATCH, "game_number": 1, "decision_msg": 50,
           "turn": 2, "phase": "Main1", "kind": "actions", "play": "Cast Grizzly Bears",
           "prompt": "SITUATION", "stale": False}
    assert j.record(adv, snap) and not j.record(adv, snap)      # once per decision
    attack = dict(adv, key="k2", decision_msg=60, kind="attack", play="No attack")
    assert j.record(attack, snap)
    assert j.record(dict(adv, key="k3", decision_msg=999, status="thinking"), snap) is False
    rows = load_journal(path)
    assert len(rows) == 2 and rows[0]["situation"] == "SITUATION" and rows[0]["options"] == ["Grizzly Bears"]

    assert grade_advice(games, rows) == 2
    verdicts = {a["kind"]: a["verdict"] for a in games[0].advice}
    assert verdicts == {"actions": "followed", "attack": "different"}
    a = next(a for a in games[0].advice if a["kind"] == "attack")
    assert a["did"] == "Attack with Grizzly Bears"
    assert advice_correct(a) is None
    a["review"] = {"better": "suggested"}
    assert advice_correct(a) is True
    grade_advice(games, rows)               # regrading keeps the review
    a = next(a for a in games[0].advice if a["kind"] == "attack")
    assert a["review"] == {"better": "suggested"}

    s = summarize(games)
    assert s["verdicts"] == {"followed": 1, "different": 1} and s["correct"] == (2, 2)
    assert "Followed" in render(games)


def _game(mid, n, seen_by_turn, turns=8, result="win"):
    return AccuracyGame(mid, n, 1, "Ladder", "Opp", result, result, True, turns, seen_by_turn)


def test_guess_grading():
    red = _game("m1", 1, {"1": {"Mountain": 1}, "2": {"Shock": 1}, "4": {"Hired Claw": 2},
                          "6": {"Burst Lightning": 1}})
    momo = _game("m2", 1, {"2": {"Plains": 1}, "3": {"Momo, Friendly Flier": 1}})
    momo2 = _game("m2", 2, {"2": {"Sage of the Skies": 1}, "4": {"Quantum Riddler": 1, "Island": 1}})
    games = [red, momo, momo2]
    assert grade_guesses(games, Guesser(META)) == 3
    assert red.guess["answer"] == "Mono-Red Aggro" and red.guess["settled"]
    assert red.guess["right_at"]["4"] is True and red.guess["top3_at"]["4"] is True
    assert red.guess["locked_turn"] is not None
    # Game 1 of a Bo3 is graded with what game 2 showed too.
    assert momo.guess["answer"] == momo2.guess["answer"] == "Azorius Momo"
    assert momo.guess["cards_seen"] == 5
    # Already graded games keep their grade; a label regrades.
    assert grade_guesses(games, Guesser(META)) == 0
    assert grade_guesses(games, Guesser(META), labels={"m2": "Boros Momo"}) == 2
    assert momo.guess["answer"] == "Boros Momo" and momo.guess["answer_source"] == "label"
    # Off-meta pile.
    odd = _game("m3", 1, {"2": {"Weird Card": 1, "Odd Thing": 1, "Strange Elf": 1, "Rare Bird": 1}})
    grade_guesses([odd], Guesser(META))
    assert odd.guess["answer"] == OTHER


def test_history_round_trip(tmp_path):
    t = _tracked()
    games = games_from_tracker(t)
    grade_guesses(games, Guesser(META))
    p = str(tmp_path / "games.json")
    save_games(games, p)
    back = load_games(p)
    assert back[0].decisions[0].kind == games[0].decisions[0].kind
    assert back[0].guess == games[0].guess


def test_snapshot_carries_decision_msg():
    t = AccuracyTracker(FakeCards())
    _feed(t, _game_lines())
    snap = tracker_snapshot(t, FakeCards())
    assert snap["decision"]["msg_id"] == 50






# ---------------- per-deck stats ----------------
def _set_deck_line(name, cards, event="Ladder"):
    req = {"EventName": event, "Summary": {"DeckId": "D1", "Name": name},
           "Deck": {"MainDeck": [{"cardId": g, "quantity": q} for g, q in cards.items()]}}
    return "[UnityCrossThreadLogger]==> EventSetDeckV3 " + json.dumps({"id": "x", "request": json.dumps(req)})


def test_deck_name_from_event_pick():
    t = AccuracyTracker(FakeCards())
    # synthetic game deck: 4x Grizzly Bears (1001) + 20x Forest (2001)
    _feed(t, [_set_deck_line("Other deck", {3001: 24}), _set_deck_line("Green Bears", {1001: 4, 2001: 20})]
          + _lines_with_answers())
    g = games_from_tracker(t)[0]
    assert g.my_deck_name == "Green Bears" and g.my_deck_id == "D1"
    assert g.my_deck_cards == {"Grizzly Bears": 4, "Forest": 20}
    # a sideboarded list (a few cards different) still finds the deck
    assert t.deck_for([1001] * 3 + [2001] * 20 + [3002], "Ladder")["name"] == "Green Bears"


def test_deck_stats_tables(tmp_path):
    from arena_stat_tracker.accuracy.decks import OFF_META, UNCLEAR, decks_json, render_decks
    a = _game("m1", 1, {}, result="win")
    a.my_deck_name, a.guess = "Bears", {"answer": "Mono-Red Aggro", "settled": True}
    b = _game("m2", 1, {}, result="loss")
    b.my_deck_name, b.on_play, b.guess = "Bears", False, {"answer": OTHER, "settled": True}
    c = _game("m3", 1, {}, result="loss")
    c.my_archetype, c.guess = {"name": "Azorius Momo"}, {"answer": "Lifegain", "settled": False}
    d = decks_json([a, b, c])
    assert d["decks"]["Bears"]["wins"] == 1 and d["decks"]["Bears"]["losses"] == 1
    assert d["decks"]["Bears"]["on_play"] == [1, 0] and d["decks"]["Bears"]["on_draw"] == [0, 1]
    assert set(d["decks"]["Bears"]["vs"]) == {"Mono-Red Aggro", OFF_META}
    assert d["decks"]["Unnamed Azorius Momo"]["vs"][UNCLEAR]["losses"] == 1
    forge = [{"me": "Bears", "opp": "Lifegain", "wins": 6, "losses": 4, "play": [4, 1], "draw": [2, 3],
              "started": "2026-12-13T10:00"}]
    text = render_decks([a, b, c], forge)
    assert "| Bears |" in text and "Simulated matchups" in text and "| Bears | Lifegain | 10 | 60% |" in text
