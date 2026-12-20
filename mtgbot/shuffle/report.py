"""Plain-language report of the shuffle checks."""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

from .analyze import Analysis, Check

NameFn = Callable[[int], str]


def _pct(x: Optional[float]) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def _p(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def _line(c: Check, name: NameFn) -> str:
    if c.key == "mulligans":
        rate = c.observed / c.n if c.n else 0
        return f"| {c.title} | {c.n} games | {int(c.observed)} ({_pct(rate)}) | (depends on your keeps) | - | not a shuffle test |"
    if c.key == "cards":
        return (f"| {c.title} | {c.n} draws | chi-square {c.observed:.1f} | df {int(c.expected)} | "
                f"{_p(c.p)} | {c.verdict()} |")
    return (f"| {c.title} | {c.n} | {c.observed:.0f} | {c.expected:.1f} | {_p(c.p)} | {c.verdict()} |")


def _table(checks: list[Check], name: NameFn) -> list[str]:
    out = ["| Check | Sample | Saw | Fair shuffle expects | p-value | Verdict |",
           "|---|---|---|---|---|---|"]
    out += [_line(c, name) for c in checks]
    return out


def _find(checks: list[Check], key: str) -> Check:
    return next(c for c in checks if c.key == key)


def render(a: Analysis, name: NameFn = lambda g: f"#{g}", title_note: str = "") -> str:
    L: list[str] = []
    L.append("# Is Arena's shuffler fair to me?")
    L.append("")
    L.append(f"_Generated {datetime.now():%Y-%m-%d %H:%M} from {a.games} games in {a.matches} matches"
             f"{title_note}._")
    L.append("")

    # ---- Headline ----
    tested = [c for c in a.overall if c.key not in ("mulligans",)]
    for checks in a.by_bucket.values():
        tested += [c for c in checks if c.key != "mulligans"]
    judged = [c for c in tested if c.enough]
    flagged = [c for c in judged if c.p < 0.01]
    L.append("## Short answer")
    L.append("")
    if not judged:
        L.append("There aren't enough recorded games yet to judge anything. Keep the watcher running "
                 "(it archives every log) and run this again after a few dozen more games.")
    elif not flagged:
        L.append(f"Nothing unusual. Across {len(judged)} checks with enough data, every result is within "
                 "what a fair, random shuffle produces.")
    else:
        L.append(f"{len(flagged)} of {len(judged)} checks look unusual (less than 1-in-100 by chance). "
                 "With this many checks, one odd result can happen by luck alone, so treat it as "
                 "a lead to re-check with more games, not proof.")
    hot_games = _find(a.by_bucket[a.buckets[-1][0]], "mulligans").n
    if hot_games < 20:
        L.append(f"Only {hot_games} game(s) so far came right after {a.hot}+ wins in a row, so that question "
                 "can't be answered yet.")
    L.append("")
    dl = _find(a.overall, "draw_lands")
    if dl.n:
        L.append(f"Your drawn cards were lands {_pct(dl.extra.get('land_rate'))} of the time; with what was "
                 f"left in your library, a fair shuffle gives {_pct(dl.extra.get('fair_rate'))}.")
        L.append("")

    # ---- Streaks ----
    L.append("## After win streaks")
    L.append("")
    L.append("Each group uses the same fair-shuffle checks, on games grouped by how many matches in a row "
             "you had just won.")
    L.append("")
    L.append("| Group | Games | Opening-hand lands (saw / fair) | Drawn lands (saw / fair) | Stuck on lands (saw / fair) | Flooded (saw / fair) |")
    L.append("|---|---|---|---|---|---|")
    for bname, _, _ in a.buckets:
        cs = a.by_bucket[bname]
        games = _find(cs, "mulligans").n

        def cell(key: str) -> str:
            c = _find(cs, key)
            if not c.n:
                return "-"
            flag = " **!**" if c.enough and c.p < 0.05 else ""
            return f"{c.observed:.0f} / {c.expected:.1f} (p {_p(c.p)}){flag}"

        L.append(f"| {bname} | {games} | {cell('opener_lands')} | {cell('draw_lands')} | {cell('screw')} | {cell('flood')} |")
    L.append("")
    hot = _find(a.by_bucket[a.buckets[-1][0]], "draw_lands")
    need5 = dl.extra.get("draws_needed_5pt") or 0
    need10 = dl.extra.get("draws_needed_10pt") or 0
    L.append(f"How much data is enough: to notice the shuffler shifting your land draws by 10 percentage points "
             f"you need about {need10} fair draws in a group; for a 5-point shift, about {need5}. "
             f"The after-{a.hot}-wins group has {hot.n} so far.")
    L.append("")

    # ---- Play / draw ----
    if a.play_draw:
        L.append("## Going first vs. second")
        L.append("")
        L.append("| | Games | Won | Win rate | Mulliganed | Drawn lands (saw / fair) | Stuck on lands (saw / fair) | Flooded (saw / fair) |")
        L.append("|---|---|---|---|---|---|---|---|")
        for row in a.play_draw:
            dl_ = (f"{row['lands_drawn']:.0f} / {row['lands_expected']:.1f} (p {_p(row['lands_p'])})"
                   if row["draws"] else "-")
            sc, fl = row["screw"], row["flood"]
            L.append(f"| {row['label']} | {row['games']} | {row['wins']} | {_pct(row['rate'])} | "
                     f"{_pct(row['mulligan_rate'])} | {dl_} | "
                     f"{(f'{sc.observed:.0f} / {sc.expected:.1f}') if sc.n else '-'} | "
                     f"{(f'{fl.observed:.0f} / {fl.expected:.1f}') if fl.n else '-'} |")
        if len(a.play_draw) == 2 and a.play_draw[0]["games"] and a.play_draw[1]["games"]:
            L.append("")
            L.append(f"Play vs. draw win-rate difference: p {_p(a.play_draw[0]['vs_other_p'])}. Going first "
                     "usually wins a bit more in Standard; that's the game, not the shuffler.")
        L.append("")

    # ---- Streak scan ----
    sc = a.scan
    if sc and sc.get("cutoffs"):
        L.append(f"## Is {a.hot} the right streak to watch?")
        L.append("")
        L.append(f"{a.hot}+ wins is the working cutoff. This table tries every cutoff instead, so the data can "
                 "show where (if anywhere) things change. Adjusted p-values allow for trying "
                 f"{sc['tries']} cutoffs; only an adjusted p under 0.05 means much.")
        L.append("")
        L.append("| After this many wins or more | Games | Drawn lands (saw / fair) | p (adjusted) | Match win rate | Rest | p (adjusted) |")
        L.append("|---|---|---|---|---|---|---|")
        for c in sc["cutoffs"]:
            L.append(f"| {c['k']}+ | {c['games']} | {c['lands_drawn']:.0f} / {c['lands_expected']:.1f} | "
                     f"{_p(c['p_draws'])} ({_p(c['p_draws_adj'])}) | {_pct(c['win_rate'])} | "
                     f"{_pct(c['win_rate_rest'])} | {_p(c['p_win'])} ({_p(c['p_win_adj'])}) |")
        L.append("")
        best = sc.get("strongest")
        if best and best["p_draws_adj"] < 0.05:
            L.append(f"The draws drift most after {best['k']}+ wins, and that holds up after adjusting. "
                     "Worth watching as more games come in.")
        else:
            L.append(f"No cutoff stands out yet. Your longest win streak in the history is {sc['longest']}.")
        L.append("")
        L.append("| Wins in a row going in | Games | Matches won | Drawn lands (saw / fair) | p |")
        L.append("|---|---|---|---|---|")
        for row in sc["lengths"]:
            L.append(f"| {row['streak']} | {row['games']} | {row['wins']} of {row['matches']} | "
                     f"{row['lands_drawn']:.0f} / {row['lands_expected']:.1f} | {_p(row['p']) if row['draws'] else '-'} |")
        L.append("")

    # ---- Win rates ----
    L.append("## Win rate by streak")
    L.append("")
    L.append("| Going in | Matches | Won | Win rate | Win rate otherwise | p-value |")
    L.append("|---|---|---|---|---|---|")
    for row in a.win_rates:
        L.append(f"| {row['bucket']} | {row['matches']} | {row['wins']} | {_pct(row['rate'])} | "
                 f"{_pct(row['others_rate'])} | {_p(row['p']) if row['matches'] else '-'} |")
    L.append("")
    L.append("Losing more after a streak is not evidence about the shuffler: ranked matchmaking pairs you "
             "with stronger opponents as you climb, and a hot streak is usually followed by ordinary results "
             "(regression to the mean). The checks above look at the cards only, so they separate the two.")
    L.append("")

    # ---- Detail ----
    L.append("## All checks, every game")
    L.append("")
    L += _table(a.overall, name)
    L.append("")
    cards = _find(a.overall, "cards")
    if cards.n:
        over = ", ".join(f"{name(g)} {o} vs {e}" for g, o, e in cards.extra.get("most_over", []))
        under = ", ".join(f"{name(g)} {o} vs {e}" for g, o, e in cards.extra.get("most_under", []))
        L.append(f"Drawn more than expected: {over}. Drawn less: {under}. (Some cards always land on each "
                 "side by luck; the chi-square p-value says whether the spread as a whole is unusual.)")
        L.append("")
    for bname, _, _ in a.buckets:
        L.append(f"### {bname[0].upper() + bname[1:]}")
        L.append("")
        L += _table(a.by_bucket[bname], name)
        L.append("")

    # ---- Method ----
    L.append("## How this was measured")
    L.append("")
    L.append("- Source: your Arena Player.log files (current, previous and the watcher's archive). Every game "
             "keeps its deck list, each hand Arena dealt (including mulligans), the cards you put on the bottom, "
             "and every card you drew, in order.")
    L.append("- Expectations are exact for each game's own deck (hypergeometric odds), so different decks mix fine.")
    L.append("- Best-of-one first hands are compared with Arena's hand smoother: Arena deals two hands and keeps the "
             "one whose land share is closer to the deck's, so those hands are less often extreme on purpose. "
             "Mulligan hands and best-of-three hands use plain odds.")
    L.append("- A draw only counts after the keep and while the library is still in random order. Scry, surveil, "
             "\"look at the top\" effects and cards put into the library pause the checks until the next shuffle.")
    L.append("- \"Stuck on lands\" and \"Flooded\" take the hand you kept as given and test only the draws after it.")
    L.append("- p-value: how often a fair shuffle gives a result at least this far from expected. Many checks are run, "
             "so expect about 1 in 20 to dip under 0.05 by chance.")
    if a.skipped:
        L.append("- Left out: " + ", ".join(f"{v} {k}" for k, v in a.skipped.items()) + ".")
    L.append("")
    return "\n".join(L)
