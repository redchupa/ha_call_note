"""Turn a recording file name into kind / counterpart / start time.

Pure module: no Home Assistant imports, so it can be unit tested alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

KIND_CALL = "call"
KIND_VOICE = "voice"
KIND_OTHER = "other"

# Samsung phone app: "통화 {who}_{YYMMDD}_{HHMMSS}.m4a"
# Older One UI versions: "통화 녹음 {who}_{YYMMDD}_{HHMMSS}.m4a"
# {who} is a contact name or number and may contain spaces.
_CALL = re.compile(
    r"^통화(?: 녹음)? (?P<who>.+)_(?P<date>\d{6})_(?P<time>\d{6})\.[A-Za-z0-9]+$"
)
# Samsung Voice Recorder: "음성 {YYMMDD}_{HHMMSS}.m4a"
_VOICE_DATED = re.compile(r"^음성 (?P<date>\d{6})_(?P<time>\d{6})\.[A-Za-z0-9]+$")
# Older Samsung Voice Recorder: "음성 004.m4a"
_VOICE_NUMBERED = re.compile(r"^음성 \d+\.[A-Za-z0-9]+$")


@dataclass(frozen=True)
class ParsedName:
    """What the file name tells us about a recording."""

    kind: str
    who: str | None
    started_at: datetime
    from_name: bool  # False when started_at came from the file mtime


def _to_datetime(date: str, time: str) -> datetime | None:
    try:
        return datetime.strptime(date + time, "%y%m%d%H%M%S")
    except ValueError:
        return None


def parse_filename(name: str, mtime: datetime) -> ParsedName:
    """Parse a recording file name. Falls back to the file mtime for the time."""
    if match := _CALL.match(name):
        started = _to_datetime(match["date"], match["time"])
        return ParsedName(
            kind=KIND_CALL,
            who=match["who"].strip(),
            started_at=started or mtime,
            from_name=started is not None,
        )
    if match := _VOICE_DATED.match(name):
        started = _to_datetime(match["date"], match["time"])
        return ParsedName(KIND_VOICE, None, started or mtime, started is not None)
    if _VOICE_NUMBERED.match(name):
        return ParsedName(KIND_VOICE, None, mtime, False)
    return ParsedName(KIND_OTHER, None, mtime, False)
