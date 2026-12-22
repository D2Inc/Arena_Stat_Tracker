from arena_stat_tracker.accuracy.collect import AccuracyGame
from arena_stat_tracker.logreader.parser import LogParser
from arena_stat_tracker.shuffle.collect import GameRecord, Hand, ShuffleTracker, merge_records, records_from_tracker
from arena_stat_tracker.tracker import db
from arena_stat_tracker.tracker.cli import main as history_main
from arena_stat_tracker.tracker.history import match_rows, queue_label, render_table, summary
from tests.test_accuracy import _set_deck_line
from tests.test_shuffle import DECK, LAND, SPELL, _build_log


def _rec(mid, gn=1, result="win", ms=1_000, event="Ladder", deck=None, **kw):
    r = GameRecord(mid, gn, ms, event, 1, True, result, result, list(deck or DECK), deck_lands=24, **kw)
    r.hands = [Hand([LAND] * 3 + [SPELL] * 4, 3, 0)]
    return r


def test_shuffle_record_gets_deck_name_opponent_turns():
    t = ShuffleTracker(None)
    deck = {LAND: 24, SPELL: 32, 9003: 4}
    lines = [_set_deck_line("Bears Deluxe", deck) + "\n"] + _build_log()
    for ev in LogParser().parse_lines(lines):
        t.feed(ev)
    r = records_from_tracker(t, None)[0]
    assert r.deck_name == "Bears Deluxe" and r.deck_id == "D1"
    assert r.opponent == "Opp" and r.turns == 6
    # an older copy without these fields picks them up on merge
    old = GameRecord.from_dict({**r.to_dict(), "deck_name": "", "opponent": "", "turns": 0,
                                "draws": [], "hands": []})
    merged = merge_records([old], [])
    assert merged[0].deck_name == "" and merge_records([r], [old])[0].deck_name == "Bears Deluxe"


def test_sync_both_histories_keeps_each_side():
    conn = db.connect(":memory:")
    s = db.sync_shuffle(conn, [_rec("m1", rank="Gold 2", opponent="Opp", turns=7),
                               _rec("m2", result="loss", ms=2_000)])
    assert (s.new, s.updated) == (2, 0)
    a = AccuracyGame("m1", 1, 1_000, "Ladder", "Opp", "win", "win", True, turns=7,
                     my_deck_name="Bears", my_deck_cards={"Forest": 24},
                     guess={"answer": "Mono-Red Aggro", "settled": True})
    b = AccuracyGame("m3", 1, 3_000, "Play", "Zed", "loss", "loss", False, turns=5)
    res = db.sync_accuracy(conn, [a, b])
    assert (res.new, res.updated) == (1, 1)
    # syncing the shuffle side again doesn't wipe the guesser's call or the deck name
    db.sync_shuffle(conn, [_rec("m1", rank="Gold 2")])
    row = conn.execute("SELECT * FROM games WHERE match_id='m1'").fetchone()
    assert row["deck_name"] == "Bears" and row["opp_deck"] == "Mono-Red Aggro"
    assert row["rank"] == "Gold 2" and row["opponent"] == "Opp" and row["turns"] == 7
    assert row["kept_lands"] == 3 and row["mulligans"] == 0 and row["on_play"] == 1
    deck = conn.execute("SELECT * FROM decks").fetchone()
    assert deck["name"] == "Bears" and deck["deck_hash"] == db.deck_hash(DECK)
    assert db.count_games(conn) == 3


def test_deck_versions_get_their_own_hash():
    other = DECK[:-1] + [LAND]
    assert db.deck_hash(DECK) == db.deck_hash(list(reversed(DECK)))
    assert db.deck_hash(DECK) != db.deck_hash(other)
    conn = db.connect(":memory:")
    db.sync_shuffle(conn, [_rec("m1", deck_name="Bears"), _rec("m2", ms=5_000, deck=other, deck_name="Bears")])
    assert conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0] == 2


def test_match_rows_bo3_and_table():
    conn = db.connect(":memory:")
    recs = [_rec("m1", 1, "win", 10_000, "Traditional_Ladder", deck_name="Bears"),
            _rec("m1", 2, "loss", 10_000, "Traditional_Ladder", deck_name="Bears"),
            _rec("m1", 3, "win", 10_000, "Traditional_Ladder", deck_name="Bears"),
            _rec("m2", 1, "loss", 20_000, "Play", deck_name="Cats")]
    for r in recs:
        r.best_of = 3 if r.match_id == "m1" else 1
        r.match_result = "win" if r.match_id == "m1" else "loss"
    db.sync_shuffle(conn, recs)
    rows = match_rows(conn)
    assert [r["match_id"] for r in rows] == ["m2", "m1"]
    m1 = rows[1]
    assert (m1["game_wins"], m1["game_losses"], m1["result"], m1["queue"]) == (2, 1, "win", "Ranked Bo3")
    assert [r["match_id"] for r in match_rows(conn, deck="bear")] == ["m1"]
    text = render_table(rows)
    assert "Ranked Bo3" in text and "2-1" in text and "LOSS" in text
    assert summary(rows).startswith("2 match(es): 1-1 (50%)")
    assert queue_label("Play") == "Play" and queue_label("Ladder") == "Ranked"


def test_cli_reads_saved_histories(tmp_path, monkeypatch, capsys):
    from arena_stat_tracker.shuffle.collect import save_records
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    save_records([_rec("m1", deck_name="Bears")], str(tmp_path / "shuffle" / "games.json"))
    assert history_main([]) == 0
    out = capsys.readouterr()
    assert "Bears" in out.out and "1 match(es): 1-0" in out.out
    assert (tmp_path / "tracker" / "games.db").exists()


# ---------------- phase 2: decks, rank, matchups ----------------
def _day_ms(day, hour=12):
    import datetime as dt
    return int(dt.datetime(2026, 12, day, hour).timestamp() * 1000)


def _stats_db():
    from arena_stat_tracker.tracker import stats  # noqa: F401
    conn = db.connect(":memory:")
    v2 = DECK[:-1] + [LAND]
    recs = [_rec("a1", 1, "win", _day_ms(11), deck_name="Bears", rank="Gold 4"),
            _rec("a2", 1, "loss", _day_ms(11, 13), deck_name="Bears", rank="Gold 3"),
            _rec("a3", 1, "win", _day_ms(12), deck=v2, deck_name="Bears", rank="Gold 3"),
            _rec("a4", 1, "win", _day_ms(12, 13), deck=v2, deck_name="Bears", rank="Gold 2"),
            _rec("b1", 1, "loss", _day_ms(12, 14), deck_name="Cats", event="Play")]
    recs[1].on_play = False
    db.sync_shuffle(conn, recs)
    db.sync_accuracy(conn, [AccuracyGame("a1", 1, _day_ms(11), "Ladder", "", "win", "win", True,
                                         my_deck_name="Bears", my_deck_cards={"Forest": 24, "Bear": 36},
                                         guess={"answer": "Mono-Red Aggro", "settled": True}),
                            AccuracyGame("a3", 1, _day_ms(12), "Ladder", "", "win", "win", True,
                                         my_deck_name="Bears", my_deck_cards={"Forest": 25, "Bear": 35},
                                         guess={"answer": "Mono-Red Aggro", "settled": True})])
    return conn


def test_deck_stats_versions_and_play_draw():
    from arena_stat_tracker.tracker.stats import deck_stats, render_decks
    res = deck_stats(_stats_db())
    bears = res[0]
    assert bears["deck"] == "Bears" and (bears["wins"], bears["losses"]) == (3, 1)
    assert (bears["on_draw"]["losses"], bears["on_play"]["wins"]) == (1, 3)
    v1, v2 = bears["versions"]
    assert (v1["wins"], v1["losses"], v2["wins"], v2["losses"]) == (1, 1, 2, 0)
    assert v2["changes"] == "+1 Forest, -1 Bear"
    text = render_decks(res)
    assert "Bears: versions" in text and "+1 Forest, -1 Bear" in text


def test_rank_by_day_and_matchups():
    from arena_stat_tracker.tracker.stats import UNCLEAR, matchup_stats, rank_history, rank_value, render_rank
    conn = _stats_db()
    h = rank_history(conn)
    assert [(d["start"], d["end"], d["end_known"]) for d in h["days"]] == [
        ("Gold 4", "Gold 3", True), ("Gold 3", "Gold 2", False)]
    assert h["peak"] == "Gold 2" and "Peak: Gold 2" in render_rank(h)
    assert rank_value("Mythic") > rank_value("Diamond 1") > rank_value("Platinum 4")
    m = {(d["deck"], d["opponent"]): d for d in matchup_stats(conn)}
    assert m[("Bears", "Mono-Red Aggro")]["wins"] == 2
    assert m[("Bears", UNCLEAR)]["matches"] == 2 and m[("Cats", UNCLEAR)]["losses"] == 1
    assert len(matchup_stats(conn, ranked_only=True)) == 2


def test_cli_views(tmp_path, monkeypatch, capsys):
    from arena_stat_tracker.shuffle.collect import save_records
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("arena_stat_tracker.tracker.cli._card_names", lambda: None)
    save_records([_rec("m1", deck_name="Bears", rank="Gold 1")], str(tmp_path / "shuffle" / "games.json"))
    for view, want in (("decks", "Bears"), ("rank", "Gold 1"), ("matchups", "Unclear")):
        assert history_main([view]) == 0
        assert want in capsys.readouterr().out


def test_copied_decks_count_with_the_original():
    from arena_stat_tracker.tracker.stats import deck_family, deck_stats
    assert deck_family("Jeskai Artifacts (3)") == "Jeskai Artifacts"
    assert deck_family("MYTHIC MIKE HYDRA FLYERS! (2)") == "MYTHIC MIKE HYDRA FLYERS!"
    assert deck_family("Imported Deck (13)") == "Imported Deck (13)"
    assert deck_family("Burn") == "Burn"
    conn = db.connect(":memory:")
    db.sync_shuffle(conn, [_rec("c1", deck_name="Jeskai"),
                           _rec("c2", ms=9_000, deck=DECK[:-1] + [LAND], deck_name="Jeskai (3)")])
    res = deck_stats(conn)
    assert [d["deck"] for d in res] == ["Jeskai"] and len(res[0]["versions"]) == 2


# ---------------- phase 3: dashboard ----------------
def test_dashboard_page(tmp_path, monkeypatch):
    from arena_stat_tracker.tracker import dashboard
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    conn = _stats_db()
    db.sync_shuffle(conn, [_rec("x1", ms=_day_ms(12, 15), deck_name="<script>alert(1)</script>")])
    data = dashboard.build_data(conn)
    assert data["scopes"]["all"]["record"]["matches"] == 6
    assert data["scopes"]["ranked"]["record"]["matches"] == 5
    assert data["scopes"]["all"]["top_deck"] == "Bears"
    page = dashboard.render_html(data)
    for sid, _ in dashboard.sections():
        assert f'id="{sid}"' in page
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)" in page
    assert "Gold 2" in page and "Mono-Red Aggro" in page
    out = dashboard.write_dashboard(conn, str(tmp_path / "d.html"))
    assert "Arena Stat Tracker" in open(out, encoding="utf-8").read()


def test_dashboard_all_stats(tmp_path, monkeypatch):
    from arena_stat_tracker.tracker import dashboard
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    page = dashboard.render_html(dashboard.build_data(_stats_db()))
    assert 'id="allstats"' in page and "Your numbers" in page and "Shuffle checks" in page


def test_shuffle_check_rows_mulligan_has_no_fair_number():
    from arena_stat_tracker.tracker import dashboard
    row = dashboard._check_row({"key": "mulligans", "title": "Mulligan rate", "n": 40,
                                "observed": 10, "expected": 0.0, "p": 1.0, "verdict": "x"})
    assert row[2] == "10 (25%)" and row[3] == "depends on your keeps" and "0.0" not in row
    row = dashboard._check_row({"key": "cards", "title": "Which cards", "n": 900, "observed": 50.5,
                                "expected": 48, "p": 0.4, "verdict": "normal"})
    assert row[2] == "chi-square 50.5" and row[3] == "df 48"


# ---------------- phase 4: tracker app ----------------
def test_tracker_app_helpers(tmp_path, monkeypatch):
    from arena_stat_tracker.tracker import app
    log = tmp_path / "Player.log"
    log.write_text("Mono path[0] = 'x'\nDETAILED LOGS: DISABLED\n")
    assert app.detailed_logs_status(str(log)) is False
    log.write_text("DETAILED LOGS: ENABLED\n")
    assert app.detailed_logs_status(str(log)) is True
    assert app.detailed_logs_status(str(tmp_path / "missing.log")) is None
    monkeypatch.setenv("ARENA_STATS_ARENA_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path / "data"))
    s = app.check_setup()
    assert s.log_found and s.detailed is True and s.ready and s.games == 0
    assert app.watcher_command()[-1] == "--watcher"


def test_meta_section(tmp_path):
    import json
    from arena_stat_tracker.tracker import dashboard
    path = tmp_path / "standard.json"
    path.write_text(json.dumps({"source": "MTGGoldfish", "format": "standard", "fetched_at": "", "archetypes": [
        {"name": "Mono-Red Aggro", "meta_share": 0.12, "colors": "R", "key_cards": ["Shock"]},
        {"name": "Azorius Control", "meta_share": 0.08, "colors": "WU"}]}))
    m = dashboard.meta_view(_stats_db(), str(path))
    red, ctl = m["decks"]
    assert red["rank"] == 1 and red["faced"] == 2 and red["record"]["wins"] == 2
    assert ctl["faced"] == 0 and m["faced_total"] == 2
    empty = dashboard.meta_view(_stats_db(), str(tmp_path / "none.json"))
    assert empty["decks"] == []


# ---------------- opt-in sharing ----------------

def _share_rec(mid, gn=1, result="win"):
    return {"match_id": mid, "game_number": gn, "started_ms": 1, "event_id": "Ladder", "best_of": 1,
            "on_play": True, "result": result, "match_result": result, "deck": [1, 2, 3],
            "opponent": "SomeStreamer", "deck_name": "My Secret Deck", "deck_id": "DECK-ID-XYZ",
            "source_log": r"C:\Users\me\Player.log", "notes": ["x"], "rank": "Gold 2"}


def test_share_off_by_default_and_anonymized(tmp_path):
    from arena_stat_tracker.tracker import share
    path = str(tmp_path / "sharing.json")
    sent = []
    post = lambda kind, sharer, data: sent.append((kind, sharer, data))  # noqa: E731
    recs = [_share_rec("m1"), _share_rec("m2"), _share_rec("m3", result="unfinished")]
    assert share.send_pending(recs, path, post=post) == 0 and not sent       # off by default
    s = share.turn_on(path)
    assert share.send_pending(recs, path, post=post) == 2
    kind, sharer, data = sent[0]
    assert kind == "games" and sharer == s["sharer"]
    for bad in ("SomeStreamer", "My Secret Deck", "DECK-ID-XYZ", "Player.log", "m1", s["key"]):
        assert bad not in data
    games = __import__("json").loads(data)["games"]
    assert {g["match_id"] for g in games} == {share.match_code("m1", s["key"]), share.match_code("m2", s["key"])}
    assert games[0]["rank"] == "Gold 2" and games[0]["deck"] == [1, 2, 3]
    # nothing is sent twice
    assert share.send_pending(recs, path, post=post) == 0 and len(sent) == 1
    share.turn_off(path)
    assert share.send_pending(recs + [_share_rec("m4")], path, post=post) == 0


def test_share_batches_and_delete(tmp_path):
    from arena_stat_tracker.tracker import share
    path = str(tmp_path / "sharing.json")
    big = [dict(_share_rec(f"m{i}"), deck=list(range(400))) for i in range(30)]
    payloads = []
    share.turn_on(str(tmp_path / "probe.json"))
    share.send_pending(big, str(tmp_path / "probe.json"), post=lambda k, s, d: payloads.append(d))
    assert len(payloads) > 1 and all(len(d) < share.MAX_CHARS for d in payloads)
    sent = []
    post = lambda kind, sharer, data: sent.append((kind, sharer))  # noqa: E731
    s = share.turn_on(path)
    assert share.send_pending(big, path, post=post) == 30 and len(sent) > 1
    sharer = s["sharer"]

    def fail(*a):
        raise OSError("offline")
    try:
        share.delete_and_turn_off(path, post=fail)
    except OSError:
        pass
    assert share.load(path)["sharer"] == sharer and not share.load(path)["enabled"]   # can retry
    share.delete_and_turn_off(path, post=post)
    assert sent[-1] == ("delete", sharer) and "sharer" not in share.load(path)
    assert share.turn_on(path)["sharer"] != sharer          # a new id next time


# ---------------- update check ----------------

def _release_json(tag, sums_ok=True):
    assets = [{"name": f"ArenaStatTracker-Setup-{tag.lstrip('v')}.exe", "browser_download_url": "https://x/setup.exe"}]
    if sums_ok:
        assets.append({"name": "SHA256SUMS.txt", "browser_download_url": "https://x/sums"})
    return {"tag_name": tag, "html_url": "https://x/rel", "assets": assets}


def test_update_check_and_versions():
    import json
    from arena_stat_tracker.tracker import update
    assert update.newer("v1.0", "0.9.9") and update.newer("0.6.1", "0.6") and not update.newer("v0.6.0", "0.6.0")
    assert not update.newer("garbage", "0.6.0")
    get = lambda url: json.dumps(_release_json("v99.0.0")).encode()  # noqa: E731
    rel = update.check(get)
    assert rel and rel.version == "99.0.0" and rel.installer_name == "ArenaStatTracker-Setup-99.0.0.exe"
    assert update.check(lambda url: json.dumps(_release_json("v0.0.1")).encode()) is None
    assert update.check(lambda url: json.dumps(_release_json("v99.0.0", sums_ok=False)).encode()) is None
    assert update.check(lambda url: json.dumps(dict(_release_json("v99.0.0"), prerelease=True)).encode()) is None


def test_update_download_checks_hash(tmp_path):
    import hashlib
    import pytest
    from arena_stat_tracker.tracker import update
    rel = update.release_from_json(_release_json("v99.0.0"))
    blob = b"installer bytes"
    good = f"{hashlib.sha256(blob).hexdigest()}  {rel.installer_name}\n{'0' * 64}  ArenaStatTracker.exe\n"
    files = {"https://x/sums": good.encode(), "https://x/setup.exe": blob}
    path = update.download(rel, str(tmp_path), get=files.__getitem__)
    assert open(path, "rb").read() == blob
    files["https://x/setup.exe"] = b"tampered"
    with pytest.raises(ValueError):
        update.download(rel, str(tmp_path / "b"), get=files.__getitem__)
    assert not (tmp_path / "b").exists()


# ---------------- live deck guess window ----------------

def test_deck_guess_switch_and_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    from arena_stat_tracker.tracker import app, guesswin
    assert not guesswin.guess_enabled()
    guesswin.set_guess_enabled(True)
    assert guesswin.guess_enabled()
    assert app.watcher_command(True)[-1] == "--guess" and "--guess" not in app.watcher_command(False)
    assert guesswin.lines_for(None)[0].startswith("Waiting")
    snap = {"in_game": True, "guesser_on": True, "opponent_cards_seen": [{"name": "A"}, {"name": "B"}],
            "opponent_guess": {"archetypes": [{"name": "Azorius Control", "probability": 0.62},
                                              {"name": "Mono-Red", "probability": 0.2},
                                              {"name": "Tiny", "probability": 0.001}],
                               "other_probability": 0.18}}
    head, rows = guesswin.lines_for(snap)
    assert head == "From 2 cards they've shown"
    assert rows == [("Azorius Control", "62%"), ("Mono-Red", "20%"), ("Off-meta deck", "18%")]
    assert "Update meta" in guesswin.lines_for(dict(snap, opponent_guess={"no_meta": True}))[0]


def test_refresh_after_match_never_raises(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    from arena_stat_tracker.tracker import refresh
    res = refresh.refresh(str(tmp_path / "missing.log"))
    assert {"accuracy", "recap", "database"} <= set(res)
    assert res["database"] == "ok" and res["games"] == "0"
    saved = json.load(open(tmp_path / "tracker" / "last_refresh.json"))
    assert saved["database"] == "ok" and saved["ms"] > 0


def test_deck_styles_sessions_and_odd_card():
    from arena_stat_tracker.tracker import dashboard
    from arena_stat_tracker.tracker.stats import current_session, deck_style, style_summary
    assert deck_style("Azorius Control") == "control" and deck_style("Mono-Red Aggro") == "aggro"
    assert deck_style("Dimir Reanimator") == "combo" and deck_style("Golgari Midrange") == "midrange"
    assert deck_style("Off-meta deck") == "" and deck_style("") == ""
    assert deck_style("Azorius Momo", {"azorius momo": "control"}) == "control"
    h = 3600 * 1000
    rows = [{"started_ms": t * h, "result": res, "on_play_g1": play, "opp_deck": opp}
            for t, res, play, opp in ((0, "win", 1, "Azorius Control"), (1, "loss", 0, "Mono-Red Aggro"),
                                      (10, "win", 1, "Dimir Reanimator"), (11, "loss", 1, ""),
                                      (12, "win", 0, "Mono-Red Aggro"))]
    sess = current_session(rows)
    assert [r["started_ms"] // h for r in sess] == [10, 11, 12]
    s = style_summary(rows)
    assert s["record"]["matches"] == 5 and s["styles"]["aggro"] == {"wins": 1, "losses": 1, "matches": 2, "winrate": 0.5}
    assert s["unknown"]["matches"] == 1 and s["play"]["matches"] == 3
    page = dashboard._overview({"record": s["record"], "rank": "", "peak": "", "first_rank": "", "play": s["play"],
                                "draw": s["draw"], "session": style_summary(sess)["record"], "session_start": 10 * h,
                                "odd": ["Too many lands (flood): 9 of 10 games"], "session_odd": [],
                                "decks": [], "recent": [], "matchups": [], "top_deck": "", "unclear": 0},
                               {"days": []})
    assert "Odd results" in page and "flood" in page and "This session" in page
    page2 = dashboard._overview({**{"record": s["record"], "rank": "", "peak": "", "first_rank": "", "play": s["play"],
                                    "draw": s["draw"], "session": s["record"], "session_start": 0},
                                 "odd": [], "session_odd": [], "decks": [], "recent": [], "matchups": [],
                                 "top_deck": "", "unclear": 0}, {"days": []})
    assert "Odd results" not in page2 and "Land luck" not in page2


def test_fan_notice_on_dashboard(tmp_path, monkeypatch):
    from arena_stat_tracker.tracker import FAN_NOTICE, dashboard
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    page = dashboard.render_html(dashboard.build_data(_stats_db()))
    assert FAN_NOTICE.startswith("Arena Stat Tracker is unofficial Fan Content permitted under the Fan Content Policy.")
    assert "Wizards of the Coast LLC" in page


def test_update_prefers_new_installer_name():
    from arena_stat_tracker.tracker import update
    data = _release_json("v99.0.0")
    old = data["assets"][0]["name"]
    data["assets"].insert(0, {"name": old.replace("ArenaStatTracker", "MTGBotTracker"),
                              "browser_download_url": "https://x/old.exe"})
    rel = update.release_from_json(data)
    assert rel.installer_name.startswith("ArenaStatTracker-Setup-")
    only_old = dict(data, assets=[a for a in data["assets"] if not a["name"].startswith("ArenaStatTracker")])
    assert update.release_from_json(only_old).installer_name.startswith("MTGBotTracker-Setup-")


def test_store_package_off_outside_windows_store():
    from arena_stat_tracker.tracker import update
    assert update.store_package() is False


def test_store_version_has_no_live_deck_guess(tmp_path, monkeypatch):
    import sys
    from arena_stat_tracker.logreader import cli
    from arena_stat_tracker.tracker import app, dashboard, guesswin, update
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    guesswin.set_guess_enabled(True)              # left on by the regular installer
    calls = []
    monkeypatch.setattr(cli, "main", lambda args: calls.append(args))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ArenaStatTracker.exe"))
    assert guesswin.available() and guesswin.guess_enabled()
    app.main(["--watcher", "--guess"])
    (tmp_path / update.STORE_MARKER).write_text("x")
    assert update.store_package() and not update.can_self_update()
    assert not guesswin.available() and not guesswin.guess_enabled()
    app.main(["--watcher", "--guess"])
    assert "--guess" in calls[0] and "--guess" not in calls[1]
    assert "guesser" not in dict(dashboard.sections())
    monkeypatch.setattr(sys, "frozen", False)
    assert "guesser" in dict(dashboard.sections())


def test_store_version_keeps_stats_in_its_package_folder(tmp_path, monkeypatch):
    from arena_stat_tracker import paths
    for k in ("MTGBOT_DATA_DIR", "ARENA_STATS_DATA_DIR"):  # keep-name
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = tmp_path / "ArenaStatTracker"
    (old / "tracker").mkdir(parents=True)
    (old / "tracker" / "app.json").write_text("{}")
    (old / "tracker" / "games.db").write_text("x")
    assert not paths.adopt_installer_data() and paths.data_dir() == str(old)
    monkeypatch.setattr(paths, "package_family", lambda: "D2Inc.ArenaStatTracker_abc")
    want = tmp_path / "Packages" / "D2Inc.ArenaStatTracker_abc" / "LocalState" / "ArenaStatTracker"
    assert paths.data_dir() == str(want)
    want.parent.mkdir(parents=True)
    assert paths.adopt_installer_data() and not paths.adopt_installer_data()
    assert (want / "tracker" / "app.json").exists() and not (want / "tracker" / "games.db").exists()
    assert (old / "tracker" / "games.db").read_text() == "x"


def test_match_table_hides_games_column_for_best_of_one():
    from arena_stat_tracker.tracker.dashboard import _match_table
    row = {"started_ms": 0, "queue": "Ranked", "deck_name": "A", "opp_deck": "B", "on_play_g1": 1, "best_of": 1,
           "game_wins": 1, "game_losses": 0, "result": "win", "rank": "Gold 1"}
    assert ">Games<" not in _match_table([row]) and ">Rank<" in _match_table([row])
    assert ">Games<" in _match_table([dict(row, best_of=3, game_wins=2)])


def test_app_icon_is_there():
    from arena_stat_tracker.tracker import app
    import os
    assert os.path.exists(app.icon_path())


def test_data_dir_keeps_the_old_folder(tmp_path, monkeypatch):
    from arena_stat_tracker import paths
    for k in ("MTGBOT_DATA_DIR", "ARENA_STATS_DATA_DIR"):  # keep-name
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.data_dir() == str(tmp_path / "ArenaStatTracker")
    (tmp_path / paths.LEGACY_DATA_FOLDER).mkdir()
    assert paths.data_dir() == str(tmp_path / paths.LEGACY_DATA_FOLDER)
    (tmp_path / "ArenaStatTracker").mkdir()
    assert paths.data_dir() == str(tmp_path / "ArenaStatTracker")
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path / "x"))
    assert paths.data_dir() == str(tmp_path / "x")


def test_arena_install_dir_setting(monkeypatch, tmp_path):
    from arena_stat_tracker import paths
    monkeypatch.setenv("ARENA_STATS_ARENA_INSTALL_DIR", str(tmp_path))
    assert paths.arena_install_candidates()[0] == str(tmp_path)


# ---------------- same opponent deck in a row ----------------
def _opp_rows(*opps):
    return [{"match_id": f"m{i}", "started_ms": 1000 * (i + 1), "opp_deck": o,
             "result": "loss" if i % 2 else "win"} for i, o in enumerate(opps)]


def test_opponent_repeats_runs_and_chance():
    from arena_stat_tracker.tracker.stats import opponent_repeats, render_repeats
    rows = _opp_rows("Red", "Red", "Red", "Blue", None, "Blue", "Off-meta deck", "Off-meta deck", "Green", "Green")
    d = opponent_repeats(rows[::-1])                     # order in doesn't matter
    assert [(r["opponent"], r["length"], r["current"]) for r in d["runs"]] == [("Green", 2, True), ("Red", 3, False)]
    assert (d["runs"][1]["wins"], d["runs"][1]["losses"]) == (2, 1)
    assert d["position"] == {"m1": 2, "m2": 3, "m9": 2}
    assert (d["known"], d["pairs"], d["repeats"], d["longest"]) == (7, 4, 3, 3)
    assert abs(d["expected"] - 4 * (3 * 2 + 2 * 1 + 2 * 1) / (7 * 6)) < 1e-9
    assert 0 < d["p"] < 0.2 and d["p"] == opponent_repeats(rows)["p"]
    text = render_repeats(d)
    assert "3 of 4 times" in text and "Right now: Green, 2 in a row." in text


def test_opponent_repeats_edge_cases():
    from arena_stat_tracker.tracker.stats import opponent_repeats, render_repeats
    for rows in ([], _opp_rows("Red"), _opp_rows("Red", None, "Red")):
        d = opponent_repeats(rows)
        assert d["runs"] == [] and d["p"] is None and "Not enough" in render_repeats(d)
    d = opponent_repeats(_opp_rows("Red", "Red", "Red"))     # only one deck: no surprise
    assert d["p"] == d["longest_p"] == 1.0
    # Red Red Red Blue: 2 of the 4 places for Blue keep the three Reds together
    assert abs(opponent_repeats(_opp_rows("Red", "Red", "Red", "Blue"))["longest_p"] - 0.5) < 0.06
    # a new match against something else ends the current run
    assert opponent_repeats(_opp_rows("Red", "Red", "Blue"))["current"] is None


def test_repeats_on_dashboard_and_cli(tmp_path, monkeypatch, capsys):
    from arena_stat_tracker.tracker import dashboard
    monkeypatch.setenv("ARENA_STATS_DATA_DIR", str(tmp_path))
    conn = db.connect(str(tmp_path / "g.db"))
    db.sync_accuracy(conn, [AccuracyGame(f"r{i}", 1, _day_ms(11, 10 + i), "Ladder", "", "win", "win", True,
                                         guess={"answer": "Mono-Red Aggro", "settled": True}) for i in range(2)])
    page = dashboard.render_html(dashboard.build_data(conn))
    assert "Same opponent deck in a row" in page
    assert page.count('<span class="tag">2 in a row</span>') >= 3     # history, All time, Ranked (This week by date)
    assert history_main(["repeats", "--db", str(tmp_path / "g.db")]) == 0
    assert "Mono-Red Aggro" in capsys.readouterr().out


# ---------------- game types ----------------
def test_game_type_from_event_id():
    from arena_stat_tracker.gametypes import classify, is_standard
    want = {"Ladder": "Standard Bo1", "Play": "Standard Bo1", "Traditional_Ladder": "Standard Bo3",
            "Traditional_Play": "Standard Bo3", "Constructed_BestOf1": "Standard Bo1",
            "Timeless_Ladder": "Timeless Bo1", "Traditional_Historic_Ladder": "Historic Bo3",
            "Alchemy_Play": "Alchemy Bo1", "Explorer_Ladder": "Pioneer Bo1", "Play_Brawl_Historic": "Brawl Bo1",
            "QuickDraft_ECL_20260223": "Quick Draft Bo1", "TradDraft_ECL_20260223": "Traditional Draft Bo3",
            "PremierDraft_ECL_20260223": "Premier Draft Bo1", "TradSealed_ECL_20260223": "Sealed Bo3",
            "Some_New_Event_20260223": "Some New Event Bo1", "": "Unknown Bo1"}
    assert {e: classify(e).label for e in want} == want
    assert classify("Some_New_Event", 3).best_of == 3
    assert is_standard("Traditional_Play") and not is_standard("Timeless_Ladder") and not is_standard("")
    assert queue_label("Timeless_Ladder") == "Timeless ranked" and queue_label("Traditional_Play") == "Play Bo3"
    assert queue_label("QuickDraft_ECL_20260223") == "Quick Draft"


def test_best_of_comes_from_the_match_rules():
    import json
    for rule, best in (("SingleElimination", 1), ("Best2of3", 3)):
        t = ShuffleTracker(None)
        lines = [ln.replace('"gameNumber": 1', f'"gameNumber": 1, "matchWinCondition": "MatchWinCondition_{rule}"')
                 for ln in _build_log()]
        assert any(rule in ln for ln in lines), json.dumps(lines[:3])
        for ev in LogParser().parse_lines(lines):
            t.feed(ev)
        assert records_from_tracker(t, None)[0].best_of == best


def _typed_db():
    conn = db.connect(":memory:")
    db.sync_shuffle(conn, [
        _rec("s1", 1, "win", _day_ms(11), deck_name="Bears", rank="Gold 4"),
        _rec("s2", 1, "loss", _day_ms(11, 13), deck_name="Bears", rank="Gold 3"),
        _rec("b1", 1, "win", _day_ms(12), "Traditional_Ladder", deck_name="Bears"),
        _rec("b1", 2, "win", _day_ms(12), "Traditional_Ladder", deck_name="Bears"),
        _rec("h1", 1, "loss", _day_ms(12, 14), "Historic_Ladder", deck_name="Cats")])
    guess = {"answer": "Mono-Red Aggro", "settled": True}
    db.sync_accuracy(conn, [AccuracyGame(m, 1, ms, ev, "", r, r, True, my_deck_name=d, guess=dict(guess, **g))
                            for m, ms, ev, r, d, g in (
                                ("s1", _day_ms(11), "Ladder", "win", "Bears", {}),
                                ("h1", _day_ms(12, 14), "Historic_Ladder", "loss", "Cats", {}),
                                ("h2", _day_ms(13), "Historic_Ladder", "win", "Cats", {"answer_source": "label"}))])
    return conn


def test_stats_split_by_game_type(tmp_path, capsys):
    from arena_stat_tracker.tracker.stats import deck_stats, type_stats
    conn = _typed_db()
    types = {t["type"]: t for t in type_stats(match_rows(conn))}
    assert {k: (t["wins"], t["losses"]) for k, t in types.items()} == {
        "Standard Bo1": (1, 1), "Standard Bo3": (1, 0), "Historic Bo1": (1, 1)}
    assert types["Standard Bo3"]["game_wins"] == 2
    assert [r["match_id"] for r in match_rows(conn, game_type="bo3")] == ["b1"]
    assert [r["match_id"] for r in match_rows(conn, game_type="Historic", limit=1)] == ["h2"]
    assert len(match_rows(conn, game_type="standard")) == 3
    assert [d["matches"] for d in deck_stats(conn, game_type="Standard Bo1")] == [2]
    # Only Standard decks are named, unless you labelled the match yourself.
    assert {r["match_id"]: r["opp_deck"] or "" for r in match_rows(conn)} == {
        "s1": "Mono-Red Aggro", "s2": "", "b1": "", "h1": "", "h2": "Mono-Red Aggro"}


def test_brawl_and_standard_brawl_stay_apart():
    conn = db.connect(":memory:")
    db.sync_shuffle(conn, [_rec("a", event="Play_Brawl_Historic"), _rec("b", event="Play_Brawl", ms=2_000)])
    assert [r["match_id"] for r in match_rows(conn, game_type="Brawl Bo1")] == ["a"]
    assert [r["match_id"] for r in match_rows(conn, game_type="Standard Brawl Bo1")] == ["b"]


def test_dashboard_has_a_view_per_game_type():
    from arena_stat_tracker.tracker.dashboard import build_data, render_html
    data = build_data(_typed_db())
    assert set(data["views"]) == {"all", "standard-bo1", "standard-bo3", "historic-bo1"}
    assert data["views"]["standard-bo3"]["scopes"]["all"]["record"]["matches"] == 1
    page = render_html(data)
    assert 'id="types"' in page and "By game type" in page and "not named" in page
    assert page.count('data-gt="historic-bo1"') == 7       # the button and six sections
    one = render_html(build_data(_stats_db()))             # one type only: no buttons
    assert 'id="types"' not in one and "By game type" not in one


def test_chance_by_luck():
    from arena_stat_tracker.tracker import dashboard
    from arena_stat_tracker.tracker.stats import even_odds_p, luck_pct
    assert [luck_pct(p) for p in (0.304, 0.0123, 0.004, 0.00996, 0.0002, 1.0, None)] == [
        "30%", "1%", "0.4%", "0.9%", "under 0.1%", "over 99%", "-"]
    assert even_odds_p(0, 0) is None and even_odds_p(3, 3) == 1.0
    assert abs(even_odds_p(9, 1) - 22 / 1024) < 1e-12 and even_odds_p(1, 9) == even_odds_p(9, 1)
    assert 'class="tag">2% chance' in dashboard._luck_tag({"wins": 9, "losses": 1})
    assert 'class="muted">75% chance' in dashboard._luck_tag({"wins": 6, "losses": 4})
    assert dashboard._luck_tag({"wins": 5, "losses": 0}) == "" == dashboard._luck_tag({"wins": 9, "losses": 9})
