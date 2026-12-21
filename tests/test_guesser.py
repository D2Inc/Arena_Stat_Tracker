import json
import os

import pytest

from arena_stat_tracker.guesser import Guesser, match_seen
from arena_stat_tracker.guesser.goldfish import Http, fetch_meta, parse_archetype_page, parse_metagame
from arena_stat_tracker.guesser.meta import Archetype, Decklist, Meta, load_meta, norm, parse_decklist
from arena_stat_tracker.logreader import replay
from arena_stat_tracker.logreader.cli import main as log_main

from synthetic_log import build
from test_logreader import FakeCards


def deck(main, side=None):
    return Decklist(main=dict(main), side=dict(side or {}))


RED = Archetype("Mono-Red Aggro", 0.10, colors="R", decks=[
    deck({"Mountain": 20, "Shock": 4, "Hired Claw": 4, "Burst Lightning": 4}, {"Abrade": 2}),
    deck({"Mountain": 19, "Shock": 3, "Hired Claw": 4, "Emberheart Challenger": 4}, {"Abrade": 2}),
])
MOMO = Archetype("Azorius Momo", 0.08, colors="WU", decks=[
    deck({"Plains": 8, "Island": 2, "Momo, Friendly Flier": 4, "Sage of the Skies": 4,
          "Quantum Riddler": 4, "Hallowed Fountain": 4}, {"No More Lies": 2}),
])
BOROS = Archetype("Boros Momo", 0.05, colors="WR", decks=[
    deck({"Plains": 4, "Mountain": 4, "Momo, Friendly Flier": 4, "Sage of the Skies": 4,
          "Nova Hellkite": 4, "Sacred Foundry": 4}),
])
CONTROL = Archetype("Azorius Control", 0.12, colors="WU", decks=[
    deck({"Island": 3, "Plains": 2, "Get Lost": 4, "Countersculpt": 4, "Day of Judgment": 3},
         {"Rest in Peace": 2}),
])
META = Meta([RED, MOMO, BOROS, CONTROL], source="test", fetched_at="2026-12-10T00:00:00Z")


def names(g):
    return [r.name for r in g.ranking]


def test_norm():
    assert norm("Jötun Grunt") == "jotun grunt"
    assert norm("Fire // Ice") == "fire"
    assert norm("A-Sage of the Skies") == "sage of the skies"
    assert norm("Avatar’s Wrath") == "avatar's wrath"


def test_parse_decklists():
    goldfish = "4 Opt\r\n2 Island\r\n\r\n1 Negate\r\n"
    d = parse_decklist(goldfish)
    assert d.main == {"Opt": 4, "Island": 2} and d.side == {"Negate": 1}
    arena = "Deck\n4 Opt (XLN) 65\n20 Island (FDN) 279\n\nSideboard\n2 Negate (FDN) 44\n"
    d = parse_decklist(arena)
    assert d.main == {"Opt": 4, "Island": 20} and d.side == {"Negate": 2}
    inline = "3 Spell Snare\n1 Island\nsideboard\n1 Spell Snare\n"
    d = parse_decklist(inline)
    assert d.main == {"Spell Snare": 3, "Island": 1} and d.side == {"Spell Snare": 1}


def test_guess_picks_archetype_from_cards():
    g = Guesser(META).guess([{"name": "Momo, Friendly Flier", "copies": 1},
                             {"name": "Quantum Riddler", "copies": 1}])
    assert g.top.name == "Azorius Momo" and g.top.probability > 0.8
    assert g.top.matched == ["Momo, Friendly Flier", "Quantum Riddler"]
    # Momo alone is shared by two decks
    g = Guesser(META).guess([{"name": "Momo, Friendly Flier", "copies": 1}])
    assert set(names(g)[:2]) == {"Azorius Momo", "Boros Momo"}
    # a red card settles it
    g = Guesser(META).guess([{"name": "Momo, Friendly Flier", "copies": 1},
                             {"name": "Nova Hellkite", "copies": 1}])
    assert g.top.name == "Boros Momo"


def test_unknown_cards_point_to_off_meta():
    g = Guesser(META).guess([{"name": c, "copies": 1} for c in ("Llanowar Elves", "Ouroboroid", "Forest")])
    assert g.other > 0.6
    assert "off-meta" in g.summary_line()
    more = ("Llanowar Elves", "Ouroboroid", "Forest", "Temple Garden", "Pawpatch Recruit", "Plains")
    assert Guesser(META).guess([{"name": c, "copies": 1} for c in more]).other > 0.95


def test_known_deck_with_swapped_cards_is_not_off_meta():
    # an Azorius Momo list with a few cards the sample lists don't play
    seen = ["Momo, Friendly Flier", "Sage of the Skies", "Quantum Riddler", "Hallowed Fountain",
            "Plains", "Island", "Geist of Saint Thalia", "Personify", "Deserted Beach"]
    g = Guesser(META).guess([{"name": c, "copies": 1} for c in seen])
    assert g.top.name == "Azorius Momo" and g.top.probability > 0.8


def test_too_many_copies_is_penalised():
    one = Guesser(META).guess([{"name": "Shock", "copies": 3}, {"name": "Hired Claw", "copies": 1}])
    assert one.top.name == "Mono-Red Aggro"
    p3 = one.top.probability
    # 4 Shocks: still fine (max 4). 6 copies: more than any list plays
    six = Guesser(META).guess([{"name": "Shock", "copies": 6}, {"name": "Hired Claw", "copies": 1}])
    assert six.ranking[0].probability < p3


def test_sideboard_counts_from_game_two():
    seen = [{"name": "Get Lost", "copies": 1}, {"name": "Rest in Peace", "copies": 1}]
    g1 = Guesser(META).guess(seen, game_number=1)
    g2 = Guesser(META).guess(seen, game_number=2)
    ctrl = lambda g: next(r for r in g.ranking if r.name == "Azorius Control")
    assert ctrl(g2).probability > ctrl(g1).probability
    assert "Rest in Peace" in ctrl(g1).unmatched and "Rest in Peace" in ctrl(g2).matched


def test_likely_unseen_cards():
    g = Guesser(META).guess([{"name": "Shock", "copies": 4}, {"name": "Hired Claw", "copies": 2}])
    unseen = {c["name"]: c for c in g.likely_unseen}
    assert "Mountain" not in unseen                     # lands left out
    assert "Shock" not in unseen                        # all copies already seen
    assert unseen["Hired Claw"]["expected_copies"] == pytest.approx(2.0, abs=0.3)
    assert "Burst Lightning" in unseen and "Emberheart Challenger" in unseen


def test_no_meta():
    g = Guesser(Meta()).guess([{"name": "Shock", "copies": 1}])
    assert g.no_meta and "arena-deck update" in g.summary_line()


def test_meta_roundtrip_and_custom_decks(tmp_path):
    path = META.save(str(tmp_path / "standard.json"))
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "Mono-Green Landfall.txt").write_text("Deck\n4 Llanowar Elves (FDN) 1\n20 Forest (FDN) 2\n",
                                                    encoding="utf-8")
    (custom / "Azorius Momo (2).txt").write_text("4 Momo, Friendly Flier\n4 Spyglass Siren\n", encoding="utf-8")
    m = load_meta(path, custom_folder=str(custom))
    by = {a.name: a for a in m.archetypes}
    assert len(by["Azorius Momo"].decks) == 2           # merged into the fetched archetype
    assert by["Mono-Green Landfall"].custom
    g = Guesser(m).guess([{"name": "Llanowar Elves", "copies": 1}, {"name": "Forest", "copies": 2}])
    assert g.top.name == "Mono-Green Landfall"
    saved = json.loads(open(path, encoding="utf-8").read())
    assert all(not a.get("custom") for a in saved["archetypes"])


METAGAME_HTML = """
<div class='archetype-tile' id='1'>
<a class="card-image-tile-link-overlay" href="/archetype/standard-azorius-momo-woe"><span>Quantum Riddler</span></a>
<div class='archetype-tile-title'>
<span class='deck-price-online'><a href="/archetype/standard-azorius-momo-woe#online">Azorius Momo</a></span>
</div>
<span class="manacost" aria-label="colors: white blue"></span>
<ul><li>Quantum Riddler</li><li>Momo, Friendly Flier</li></ul>
<div class='archetype-tile-statistics'>
<div class='archetype-tile-statistic-name'>META%</div>
<div class='archetype-tile-statistic-value'>
8.0%
<span class='archetype-tile-statistic-value-extra-data'>
(118)
</span></div></div></div>
<div class='archetype-tile' id='2'>
<div class='archetype-tile-title'><a href="/archetype/standard-avatars-wrath-woe#paper">Avatar&#39;s Deck</a></div>
<span class="manacost" aria-label="colors: red"></span>
<div class='archetype-tile-statistics'>META%</div><div class='archetype-tile-statistic-value'>0.2%</div>
</div>
"""

ARCHETYPE_HTML = """
<input type="hidden" name="deck_input[deck]" id="deck_input_deck" value="4 Momo, Friendly Flier
4 Avatar's Wrath
8 Plains
sideboard
2 No More Lies
" autocomplete="off" />
<a href="/deck/111#online">x</a><a href="/deck/111#paper">x</a><a href="/deck/222#paper">x</a>
"""


def test_goldfish_parsers():
    arch = parse_metagame(METAGAME_HTML)
    assert [a.name for a in arch] == ["Azorius Momo", "Avatar's Deck"]
    a = arch[0]
    assert a.url == "/archetype/standard-azorius-momo-woe" and a.meta_share == pytest.approx(0.08)
    assert a.count == 118 and a.colors == "WU" and a.key_cards == ["Quantum Riddler", "Momo, Friendly Flier"]
    rep, ids = parse_archetype_page(ARCHETYPE_HTML)
    assert rep.main == {"Momo, Friendly Flier": 4, "Avatar's Wrath": 4, "Plains": 8}
    assert rep.side == {"No More Lies": 2}
    assert ids == ["111", "222"]


def test_fetch_meta_with_fake_site():
    pages = {
        "/metagame/standard/full": METAGAME_HTML,
        "/archetype/standard-azorius-momo-woe": ARCHETYPE_HTML,
        "/deck/download/111": "4 Momo, Friendly Flier\r\n4 Quantum Riddler\r\n\r\n2 Negate\r\n",
        "/deck/download/222": "4 Momo, Friendly Flier\r\n2 Quantum Riddler\r\n",
    }
    calls = []

    def opener(url):
        calls.append(url)
        return pages[url.replace("https://www.mtggoldfish.com", "")]

    meta = fetch_meta(http=Http(opener=opener), min_share=0.003)
    assert [a.name for a in meta.archetypes] == ["Azorius Momo"]   # 0.2% one skipped
    assert len(meta.archetypes[0].decks) == 3
    assert meta.fetched_at.endswith("Z") and meta.source == "mtggoldfish"
    assert not any("avatars-wrath" in c for c in calls)


def test_match_seen_and_log_review(tmp_path, capsys):
    t = replay(_write_log(tmp_path), FakeCards())
    seen = {s["name"]: s for s in match_seen(t.matches[0])}
    assert set(seen) == {"Mountain", "Shock"}
    meta_path = META.save(str(tmp_path / "standard.json"))
    log_main(["--no-cards", "--offline", "--guess", "--meta", meta_path, "review", _write_log(tmp_path)])
    out = capsys.readouterr().out
    assert "Opponent deck:" in out


def test_guesser_cli(tmp_path, capsys):
    from arena_stat_tracker.guesser.cli import main
    meta_path = META.save(str(tmp_path / "standard.json"))
    main(["--no-cards", "--meta", meta_path, "guess", "--cards",
          "Momo, Friendly Flier; Nova Hellkite; 2 Sage of the Skies"])
    out = capsys.readouterr().out
    assert out.startswith("Opponent deck: Boros Momo")
    assert "matches 3/3" in out
    state = tmp_path / "live_state.json"
    state.write_text(json.dumps({"game_number": 1, "opponent_cards_seen": [
        {"name": "Get Lost", "copies": 1}, {"name": "Countersculpt", "copies": 1}]}), encoding="utf-8")
    main(["--no-cards", "--meta", meta_path, "guess", "--state", str(state), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["archetypes"][0]["name"] == "Azorius Control"
    main(["--no-cards", "--meta", meta_path, "list"])
    assert "Mono-Red Aggro" in capsys.readouterr().out


def _write_log(tmp_path):
    p = tmp_path / "Player.log"
    if not p.exists():
        p.write_text("".join(build()), encoding="utf-8")
    return str(p)
