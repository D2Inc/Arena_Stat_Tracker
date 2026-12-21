"""Split Arena's Player.log into structured events.

Arena writes a header line such as::

    [UnityCrossThreadLogger]11/2/2026 7:06:18 PM: Match to ABC123: GreToClientEvent

followed by a JSON payload. Server-to-client payloads sit on one line; client-to-server
payloads are pretty-printed over many lines. Some front-door messages put the JSON on
the header line itself. ``LogParser`` copes with all three, and can be fed line by line
so the same code serves live tailing and saved-log replay.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Optional

HEADER_PREFIX = "[UnityCrossThreadLogger]"
_MATCH_HEADER = re.compile(
    r"^(?P<when>.*?): (?:(?P<src>\S+) to (?P<dst>\S+)): (?P<label>\w+)\s*$"
)
_DETAILED = "DETAILED LOGS:"
_MONO_PATH = re.compile(r"^Mono path\[0\] = '(?P<path>.+)/MTGA_Data/Managed'")
_RESPONSE = re.compile(r"^<== (?P<label>[A-Za-z_]+)\(")

# Event kinds emitted by the parser.
GRE_TO_CLIENT = "gre_to_client"
CLIENT_TO_GRE = "client_to_gre"
MATCH_ROOM = "match_room_state"
OTHER_JSON = "other_json"
DETAILED_LOGS = "detailed_logs"
INSTALL_DIR = "install_dir"


@dataclass
class LogEvent:
    kind: str
    label: str = ""
    header: str = ""
    payload: Any = None
    line_no: int = 0
    extra: dict = field(default_factory=dict)


def _kind_for(label: str, payload: Any) -> str:
    if isinstance(payload, dict):
        if "greToClientEvent" in payload:
            return GRE_TO_CLIENT
        if "matchGameRoomStateChangedEvent" in payload:
            return MATCH_ROOM
        if "clientToMatchServiceMessageType" in payload or label.startswith("ClientToGre"):
            return CLIENT_TO_GRE
    return OTHER_JSON


class LogParser:
    """Incremental parser. Call :meth:`feed` with each line (newline optional)."""

    # A pretty-printed payload bigger than this is abandoned rather than buffered forever.
    MAX_BUFFER_LINES = 20000

    def __init__(self) -> None:
        self.line_no = 0
        self._header: Optional[str] = None
        self._label = ""
        self._buf: list[str] = []
        self._depth = 0
        self.bad_payloads = 0

    def feed(self, line: str) -> Iterator[LogEvent]:
        self.line_no += 1
        line = line.rstrip("\r\n")

        if self._buf:
            self._buf.append(line)
            self._depth += _brace_delta(line)
            if self._depth <= 0 or len(self._buf) > self.MAX_BUFFER_LINES:
                text = "\n".join(self._buf)
                self._buf = []
                self._depth = 0
                ev = self._decode(text)
                if ev:
                    yield ev
            return

        if line.startswith(HEADER_PREFIX):
            rest = line[len(HEADER_PREFIX):]
            brace = rest.find("{")
            m = _MATCH_HEADER.match(rest)
            if m:
                self._header = rest
                self._label = m.group("label")
            elif brace >= 0:
                # JSON on the header line itself.
                self._header = rest[:brace]
                self._label = rest[:brace].strip().split(" ")[-1] if rest[:brace].strip() else ""
                ev = self._decode(rest[brace:])
                self._header = None
                if ev:
                    yield ev
            else:
                self._header = rest
                self._label = rest.strip()
            return

        if line.startswith("{") and self._header is not None:
            depth = _brace_delta(line)
            if depth <= 0:
                ev = self._decode(line)
                if ev:
                    yield ev
            else:
                self._buf = [line]
                self._depth = depth
            return

        if line.startswith(_DETAILED):
            yield LogEvent(DETAILED_LOGS, payload=line.split(":", 1)[1].strip(), line_no=self.line_no)
            return

        m = _MONO_PATH.match(line)
        if m:
            yield LogEvent(INSTALL_DIR, payload=m.group("path"), line_no=self.line_no)
            return

        m = _RESPONSE.match(line)
        if m:
            # "<== RankGetCombinedRankInfo(id)" with its JSON on the next line.
            self._header = line
            self._label = m.group("label")
            return

        # Any other plain line ends the current header's scope.
        if line.strip():
            self._header = None

    def _decode(self, text: str) -> Optional[LogEvent]:
        header, label = self._header or "", self._label
        self._header = None
        try:
            payload = json.loads(text)
        except ValueError:
            self.bad_payloads += 1
            return None
        return LogEvent(_kind_for(label, payload), label=label, header=header,
                        payload=payload, line_no=self.line_no)

    def parse_lines(self, lines: Iterable[str]) -> Iterator[LogEvent]:
        for line in lines:
            yield from self.feed(line)


def _brace_delta(line: str) -> int:
    """Net count of ``{``/``[`` minus ``}``/``]`` outside JSON strings."""
    depth = 0
    in_str = False
    esc = False
    for ch in line:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
    return depth


def iter_log_events(path: str) -> Iterator[LogEvent]:
    """Parse a saved log file from the start."""
    parser = LogParser()
    if path.endswith(".gz"):
        import gzip
        fh = gzip.open(path, "rt", encoding="utf-8", errors="replace")
    else:
        fh = open(path, encoding="utf-8", errors="replace")
    with fh:
        yield from parser.parse_lines(fh)
