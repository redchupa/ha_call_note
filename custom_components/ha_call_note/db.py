"""SQLite store for recordings and their timed transcript segments.

All methods are blocking; call them through hass.async_add_executor_job.
Pure module: no Home Assistant imports.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
import re
import sqlite3
import threading
from typing import Any

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    who         TEXT,
    started_at  TEXT NOT NULL,
    duration    REAL,
    plan        TEXT,
    status      TEXT NOT NULL,
    progress    REAL NOT NULL DEFAULT 0,
    error       TEXT,
    added_at    TEXT NOT NULL,
    done_at     TEXT
);
CREATE TABLE IF NOT EXISTS segments (
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    start_s      REAL NOT NULL,
    end_s        REAL NOT NULL,
    text         TEXT NOT NULL,
    text_nospace TEXT NOT NULL,
    PRIMARY KEY (recording_id, idx)
);
CREATE INDEX IF NOT EXISTS idx_recordings_status ON recordings(status);
CREATE INDEX IF NOT EXISTS idx_recordings_started ON recordings(started_at);
"""

_SPACES = re.compile(r"\s+")


def squash(text: str) -> str:
    """Drop all whitespace so '냉장 고' and '냉장고' match each other."""
    return _SPACES.sub("", text)


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class NoteDB:
    """Thin wrapper around one SQLite file."""

    def __init__(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- recordings -------------------------------------------------

    def known_paths(self) -> dict[str, int]:
        """path -> size for every recording already registered."""
        with self._lock:
            rows = self._conn.execute("SELECT path, size FROM recordings").fetchall()
        return {row["path"]: row["size"] for row in rows}

    def add_recording(
        self, path: str, name: str, size: int, kind: str, who: str | None, started_at: datetime
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO recordings"
                " (path, name, size, kind, who, started_at, status, added_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path,
                    name,
                    size,
                    kind,
                    who,
                    started_at.isoformat(timespec="seconds"),
                    STATUS_PENDING,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            self._conn.commit()
            return cur.lastrowid if cur.rowcount else 0

    def next_job(self) -> dict[str, Any] | None:
        """Unfinished recording to work on: resume 'processing' first, then newest first.

        Newest first so a call from today is searchable within minutes even while
        years of old recordings are still waiting in the backlog.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recordings WHERE status IN (?, ?)"
                " ORDER BY status = ? DESC, started_at DESC, id DESC LIMIT 1",
                (STATUS_PROCESSING, STATUS_PENDING, STATUS_PROCESSING),
            ).fetchone()
        return dict(row) if row else None

    def set_plan(self, rec_id: int, duration: float, plan: list[tuple[float, float]]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET duration = ?, plan = ?, status = ?, error = NULL"
                " WHERE id = ?",
                (duration, json.dumps(plan), STATUS_PROCESSING, rec_id),
            )
            self._conn.commit()

    def done_segment_count(self, rec_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE recording_id = ?", (rec_id,)
            ).fetchone()
        return int(row[0])

    def save_segment(
        self, rec_id: int, idx: int, start: float, end: float, text: str, progress: float
    ) -> None:
        text = text.strip()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO segments"
                " (recording_id, idx, start_s, end_s, text, text_nospace)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (rec_id, idx, start, end, text, squash(text)),
            )
            self._conn.execute(
                "UPDATE recordings SET progress = ? WHERE id = ?", (progress, rec_id)
            )
            self._conn.commit()

    def finish(self, rec_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET status = ?, progress = 100, done_at = ? WHERE id = ?",
                (STATUS_DONE, datetime.now().isoformat(timespec="seconds"), rec_id),
            )
            self._conn.commit()

    def fail(self, rec_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET status = ?, error = ? WHERE id = ?",
                (STATUS_ERROR, error[:500], rec_id),
            )
            self._conn.commit()

    def reset(self, rec_id: int) -> bool:
        """Throw away the transcript and queue the recording again."""
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE recording_id = ?", (rec_id,))
            cur = self._conn.execute(
                "UPDATE recordings SET status = ?, progress = 0, plan = NULL,"
                " error = NULL, done_at = NULL WHERE id = ?",
                (STATUS_PENDING, rec_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def retry_errors(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE recordings SET status = ?, error = NULL WHERE status = ?",
                (STATUS_PENDING, STATUS_ERROR),
            )
            self._conn.commit()
            return cur.rowcount

    # ---- read side (sensors, panel) ----------------------------------

    def stats(self) -> dict[str, Any]:
        with self._lock:
            counts = {
                row["status"]: row["n"]
                for row in self._conn.execute(
                    "SELECT status, COUNT(*) AS n FROM recordings GROUP BY status"
                )
            }
            current = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, progress"
                " FROM recordings WHERE status = ? LIMIT 1",
                (STATUS_PROCESSING,),
            ).fetchone()
            last = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, done_at"
                " FROM recordings WHERE status = ? ORDER BY done_at DESC LIMIT 1",
                (STATUS_DONE,),
            ).fetchone()
        return {
            "pending": counts.get(STATUS_PENDING, 0) + counts.get(STATUS_PROCESSING, 0),
            "done": counts.get(STATUS_DONE, 0),
            "error": counts.get(STATUS_ERROR, 0),
            "current": dict(current) if current else None,
            "last": dict(last) if last else None,
        }

    def list_recordings(
        self, kind: str | None = None, limit: int = 200, offset: int = 0
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, name, kind, who, started_at, duration, status, progress, error"
            " FROM recordings"
        )
        args: list[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            args.append(kind)
        sql += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def get_recording(self, rec_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, path, name, kind, who, started_at, duration, status, progress"
                " FROM recordings WHERE id = ?",
                (rec_id,),
            ).fetchone()
        return dict(row) if row else None

    def transcript(self, rec_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self._conn.execute(
                    "SELECT idx, start_s, end_s, text FROM segments"
                    " WHERE recording_id = ? ORDER BY idx",
                    (rec_id,),
                )
            ]

    def search(self, keyword: str, limit: int = 100) -> list[dict[str, Any]]:
        """Segments whose text contains keyword, ignoring spaces. Newest first."""
        needle = squash(keyword)
        if not needle:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.recording_id, s.idx, s.start_s, s.end_s, s.text,"
                " r.name, r.kind, r.who, r.started_at, r.duration,"
                " (SELECT text FROM segments p WHERE p.recording_id = s.recording_id"
                "   AND p.idx = s.idx - 1) AS prev_text,"
                " (SELECT text FROM segments n WHERE n.recording_id = s.recording_id"
                "   AND n.idx = s.idx + 1) AS next_text"
                " FROM segments s JOIN recordings r ON r.id = s.recording_id"
                " WHERE s.text_nospace LIKE ? ESCAPE '\\'"
                " ORDER BY r.started_at DESC, s.idx ASC LIMIT ?",
                (f"%{_like_escape(needle)}%", limit),
            ).fetchall()
        return [dict(r) for r in rows]
