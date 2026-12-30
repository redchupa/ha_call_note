"""Files the owner takes away: the recording as it is, or as MP3.

An MP3 is finished on disk before it is sent. Phone apps hand the link to the
system's download manager, which asks for the file again and wants its size, so
a conversion that is streamed while it runs would not survive there.

Pure module: the ffmpeg path is passed in, no Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import time
from urllib.parse import quote

from .audio import AudioError, run_ffmpeg

KEEP_SECONDS = 3600  # how long a finished MP3 stays for a second try


def download_name(path: str, mp3: bool = False) -> str:
    """The recording's own file name, safe to put in a URL and on any phone or PC."""
    stem, ext = os.path.splitext(os.path.basename(path))
    stem = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|%#\ud800-\udfff]+', "_", stem).strip(" .") or "recording"
    return stem + (".mp3" if mp3 else ext.lower())


def attachment_header(name: str) -> str:
    """Content-Disposition that saves the file under this name.

    Recording names are mostly Korean, which a plain filename= cannot carry:
    filename* (RFC 5987) has the real name, filename= a plain one for clients
    that do not read it.
    """
    plain = name if name.isascii() and name.isprintable() and not set(name) & set('"\\') else (
        "recording" + os.path.splitext(name)[1]
    )
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='', errors='replace')}"


class Mp3Maker:
    """Makes MP3 copies in a temporary folder, one at a time. The original is only read."""

    def __init__(self, folder: str) -> None:
        self._folder = folder
        self._lock = asyncio.Lock()

    def _target(self, path: str) -> str:
        stat = os.stat(path)
        key = hashlib.sha256(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8", "surrogateescape")).hexdigest()
        os.makedirs(self._folder, mode=0o700, exist_ok=True)
        return os.path.join(self._folder, f"{key[:32]}.mp3")

    async def get(self, ffmpeg: str, path: str) -> str:
        """Path of the finished MP3 (raises AudioError or OSError)."""
        if path.lower().endswith(".mp3"):
            return path
        async with self._lock:
            target = await asyncio.to_thread(self._target, path)
            if await asyncio.to_thread(os.path.isfile, target):
                return target
            part = target + ".part"
            try:
                code, _, stderr = await run_ffmpeg(
                    ffmpeg, "-loglevel", "error", "-y", "-i", path,
                    "-vn", "-c:a", "libmp3lame", "-q:a", "3", "-f", "mp3", part,
                )
                if code != 0:
                    raise AudioError(stderr.strip() or "ffmpeg failed")
                await asyncio.to_thread(os.replace, part, target)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            return target

    def purge(self, max_age: float = KEEP_SECONDS) -> None:
        """Delete finished copies older than this. Blocking."""
        try:
            with os.scandir(self._folder) as entries:
                old = [e.path for e in entries if e.name.endswith(".mp3") and time.time() - e.stat().st_mtime > max_age]
        except OSError:
            return
        for path in old:
            try:
                os.remove(path)
            except OSError:
                continue

    def clear(self) -> None:
        """Delete every copy. Blocking."""
        shutil.rmtree(self._folder, ignore_errors=True)
