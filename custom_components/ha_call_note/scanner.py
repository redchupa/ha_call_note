"""Find audio files in the watched folders. Blocking; run in the executor."""

from __future__ import annotations

from dataclasses import dataclass
import os
from urllib.parse import quote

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


_AUDIO_SUFFIXES = (".m4a", ".mp3", ".amr", ".3gp", ".aac", ".ogg", ".opus", ".wav", ".flac", ".mp4")


def unsafe_folder(folder: str, config_dir: str) -> bool:
    """A folder this integration must never watch (and so never delete in): the
    file system root, a system folder, or Home Assistant's own configuration
    folder and anything above or inside it."""
    try:
        real = os.path.realpath(folder)
        conf = os.path.realpath(config_dir)
    except (OSError, ValueError):
        return True
    if real == os.path.dirname(real):  # the root itself
        return True
    try:
        if os.path.commonpath([real, conf]) in (real, conf):
            return True
    except ValueError:  # different drives
        pass
    first = real.replace("\\", "/").strip("/").split("/")[0].lower()
    return first in {"ssl", "backup", "addons", "addon_configs", "etc", "bin", "usr", "proc", "sys", "dev", "root", "boot", "lib"}


def storage_problem(path: str, folders: list[str]) -> str | None:
    """Why a recording's file could not be read.

    None: the file is there (the file itself is bad). 'missing': the file is
    gone but its folder is fine. 'storage': the watched folder cannot be read
    or is empty, as when a network share is not mounted. Then nothing is wrong
    with the recording and it must wait.
    """
    if os.path.isfile(path):
        return None
    for folder in folders:
        try:
            inside = os.path.commonpath([os.path.abspath(folder), os.path.abspath(path)]) == os.path.abspath(folder)
        except ValueError:
            inside = False
        if not inside:
            continue
        try:
            with os.scandir(folder) as entries:
                usable = any(True for _ in entries)
        except OSError:
            usable = False
        return "missing" if usable else "storage"
    return "missing"


def delete_file(path: str, folders: list[str]) -> int | None:
    """Delete one audio file inside a watched folder. Returns the bytes freed,
    0 when the file was already gone, None when it may not or could not be deleted."""
    if not path.lower().endswith(_AUDIO_SUFFIXES):
        return None  # only ever recordings, whatever a database row says
    if not os.path.lexists(path):
        return 0
    real = playable_path(path, folders)
    if real is None:
        return None
    try:
        size = os.stat(real).st_size
        os.remove(real)
    except OSError:
        return None
    return size


def sizes(paths: list[str]) -> dict[str, int]:
    """Current size of each path (missing files are left out)."""
    result: dict[str, int] = {}
    for path in paths:
        try:
            result[path] = os.stat(path).st_size
        except OSError:
            continue
    return result


def attachment_header(path: str) -> str:
    """Content-Disposition that saves the file under its own name.

    Recording names are mostly Korean, which a plain filename= cannot carry:
    filename* (RFC 5987) has the real name, filename= a plain one for clients
    that do not read it.
    """
    name = os.path.basename(path)
    plain = name if name.isascii() and name.isprintable() and not set(name) & set('"\\') else (
        "recording" + os.path.splitext(name)[1].lower()
    )
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='', errors='replace')}"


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
