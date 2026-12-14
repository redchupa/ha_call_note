"""Find audio files in the watched folders. Blocking; run in the executor."""

from __future__ import annotations

from dataclasses import dataclass
import os

# Synology keeps thumbnails in @eaDir and deleted files in #recycle.
_SKIP_DIR_PREFIXES = (".", "@", "#")
_SKIP_FILE_PREFIXES = (".", "~")
_SKIP_FILE_SUFFIXES = (".tmp", ".part", ".partial", ".syncing", ".download")


@dataclass(frozen=True)
class FoundFile:
    path: str
    name: str
    size: int
    mtime: float


def scan_folders(folders: list[str], extensions: tuple[str, ...]) -> dict[str, FoundFile]:
    """Walk every folder recursively and return audio files by path."""
    found: dict[str, FoundFile] = {}
    for folder in folders:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(_SKIP_DIR_PREFIXES)]
            for name in files:
                lower = name.lower()
                if (
                    name.startswith(_SKIP_FILE_PREFIXES)
                    or lower.endswith(_SKIP_FILE_SUFFIXES)
                    or not lower.endswith(extensions)
                ):
                    continue
                path = os.path.join(root, name)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                if stat.st_size > 0:
                    found[path] = FoundFile(path, name, stat.st_size, stat.st_mtime)
    return found


def sizes(paths: list[str]) -> dict[str, int]:
    """Current size of each path (missing files are left out)."""
    result: dict[str, int] = {}
    for path in paths:
        try:
            result[path] = os.stat(path).st_size
        except OSError:
            continue
    return result


def playable_path(path: str, folders: list[str]) -> str | None:
    """Resolved file path if it is an existing file inside a watched folder.

    The audio view only ever serves paths from the database, but checking that
    they still sit under a configured folder (after resolving symlinks and '..')
    keeps a stale or tampered row from exposing any other file.
    """
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return None
    if not os.path.isfile(real):
        return None
    for folder in folders:
        root = os.path.realpath(folder)
        if os.path.commonpath([root, real]) == root and real != root:
            return real
    return None
