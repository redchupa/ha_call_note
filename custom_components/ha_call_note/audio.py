"""Audio helpers built on the ffmpeg binary Home Assistant already ships.

- probe the duration
- find silences (silencedetect)
- plan 5~30 s segments that cut at silences
- decode one segment to 16 kHz mono 16-bit PCM

Pure module: the ffmpeg path is passed in, no Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import re

SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # mono, 16-bit

MIN_SEGMENT = 5.0
MAX_SEGMENT = 30.0  # Whisper listens in windows of exactly this length
SLIVER = 0.1  # seconds over MAX_SEGMENT that are dropped instead of sent
# A pause this long is a clean place to cut. Shorter ones (a breath between words)
# are only used when a window has no clean pause, so a word is not cut in half.
CLEAN_PAUSE = 0.4
SHORTEST_PAUSE = 0.15

_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_SILENCE_START = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")


class AudioError(Exception):
    """ffmpeg could not read the file."""


def parse_duration(ffmpeg_stderr: str) -> float | None:
    """Read 'Duration: 00:39:03.71' from ffmpeg output."""
    if match := _DURATION.search(ffmpeg_stderr):
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return None


def parse_silences(ffmpeg_stderr: str, duration: float) -> list[tuple[float, float]]:
    """Read silencedetect lines into (start, end) pairs."""
    silences: list[tuple[float, float]] = []
    start: float | None = None
    for line in ffmpeg_stderr.splitlines():
        if match := _SILENCE_START.search(line):
            start = max(0.0, float(match[1]))
        elif (match := _SILENCE_END.search(line)) and start is not None:
            silences.append((start, float(match[1])))
            start = None
    if start is not None:  # silence runs to the end of the file
        silences.append((start, duration))
    return silences


def plan_segments(
    duration: float,
    silences: list[tuple[float, float]],
    min_len: float = MIN_SEGMENT,
    max_len: float = MAX_SEGMENT,
) -> list[tuple[float, float]]:
    """Split [0, duration] into pieces of at most max_len seconds.

    Each cut is placed in the middle of a silence that lies between min_len and
    max_len after the previous cut: the latest pause of at least CLEAN_PAUSE
    seconds, else the longest shorter pause, else the cut is forced at max_len.
    """
    if duration <= 0:
        return []
    pauses = sorted(((s + e) / 2, e - s) for s, e in silences)
    segments: list[tuple[float, float]] = []
    start = 0.0
    while duration - start > max_len:
        window = [p for p in pauses if start + min_len < p[0] <= start + max_len]
        clean = [p for p in window if p[1] >= CLEAN_PAUSE - 1e-6]
        if clean:
            cut = clean[-1][0]
        elif window:
            cut = max(window, key=lambda p: p[1])[0]
        else:
            cut = start + max_len
        segments.append((round(start, 2), round(cut, 2)))
        start = cut
    remainder = duration - start
    if segments and remainder < 1.0:
        # Too short to stand alone: it joins the piece before it. When that gets
        # longer than max_len, the two are divided again at an earlier point.
        last_start, _ = segments.pop()
        if duration - last_start > max_len:
            window = [p for p in pauses if last_start + min_len < p[0] < duration - min_len]
            cut = round(max(window, key=lambda p: p[1])[0] if window else duration - min_len, 2)
            segments.append((last_start, cut))
            last_start = cut
        segments.append((last_start, round(duration, 2)))
    else:
        segments.append((round(start, 2), round(duration, 2)))
    return segments


async def run_ffmpeg(ffmpeg: str, *args: str) -> tuple[int, bytes, str]:
    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, stdout, stderr.decode("utf-8", "replace")


async def analyze(
    ffmpeg: str, path: str, noise_db: int = -35, min_silence: float = SHORTEST_PAUSE
) -> tuple[float, list[tuple[float, float]]]:
    """Return (duration, silences) with one decoding pass over the file."""
    code, _, stderr = await run_ffmpeg(
        ffmpeg,
        "-nostats",
        "-i",
        path,
        "-vn",
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_silence}",
        "-f",
        "null",
        "-",
    )
    duration = parse_duration(stderr)
    if code != 0 or duration is None:
        raise AudioError(stderr.strip().splitlines()[-1] if stderr.strip() else "ffmpeg failed")
    return duration, parse_silences(stderr, duration)


async def decode_segment(ffmpeg: str, path: str, start: float, end: float) -> bytes:
    """Decode [start, end) to raw 16 kHz mono s16le PCM."""
    code, stdout, stderr = await run_ffmpeg(
        ffmpeg,
        "-loglevel",
        "error",
        "-ss",
        f"{start:.2f}",
        "-t",
        f"{max(0.1, end - start):.2f}",
        "-i",
        path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "s16le",
        "-",
    )
    if code != 0:
        raise AudioError(stderr.strip() or "ffmpeg failed")
    # A few hundredths of a second in a second window make faster-whisper fail on
    # the whole piece (word timestamps, IndexError). Rounded cuts and plans made
    # before v0.18.2 can have such a sliver.
    limit = int(MAX_SEGMENT * BYTES_PER_SECOND)
    if limit < len(stdout) <= limit + int(SLIVER * BYTES_PER_SECOND):
        return stdout[:limit]
    return stdout
