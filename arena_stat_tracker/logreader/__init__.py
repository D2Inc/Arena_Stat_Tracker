"""Arena Player.log reader: parse, rebuild game state, tail live, archive."""
from .parser import LogEvent, LogParser, iter_log_events
from .state import Game, Match, Tracker

__all__ = ["LogEvent", "LogParser", "iter_log_events", "Game", "Match", "Tracker", "replay"]


def replay(path, cards=None):
    """Parse a saved log and return the Tracker with every match in it."""
    t = Tracker(cards)
    for ev in iter_log_events(path):
        t.feed(ev)
    return t
