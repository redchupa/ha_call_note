"""SQLite store for recordings and their timed transcript segments.

All methods are blocking; call them through hass.async_add_executor_job.
Pure module: no Home Assistant imports.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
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

# Columns added after v0.2.0. Existing databases get them with ALTER TABLE.
_ADDED_COLUMNS = {
    "recordings": {
        "title": "TEXT",  # one-line summary written by the refine step
        "refined_at": "TEXT",
        "refine_passes": "INTEGER",
    },
    "segments": {
        "text_fixed": "TEXT",  # corrected text; NULL when the raw text was kept
        "fixed_nospace": "TEXT",
        # How many times the STT engine failed on this piece; 0 or NULL once it worked.
        "failed": "INTEGER",
    },
}

MAX_TITLE = 120
# A failed piece is tried again this many times in all before it is left alone.
MAX_SEGMENT_TRIES = 3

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
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        for table, columns in _ADDED_COLUMNS.items():
            have = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, sql_type in columns.items():
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
                    if (table, name) == ("segments", "failed"):
                        # Before v0.3.1 a failed piece was stored as an empty line, the
                        # same as real silence. Try every empty line once more: silence
                        # comes back empty again and is then marked as fine.
                        self._conn.execute("UPDATE segments SET failed = 1 WHERE text = ''")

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
        self,
        rec_id: int,
        idx: int,
        start: float,
        end: float,
        text: str | None,
        progress: float | None,
    ) -> None:
        """Store one piece. text None means the STT engine failed on it.

        A failure keeps any earlier text and counts one more failed try; a success
        replaces the text, clears the count and drops a correction made for old text.
        """
        failed = text is None
        text = "" if text is None else text.strip()
        with self._lock:
            self._conn.execute(
                "INSERT INTO segments"
                " (recording_id, idx, start_s, end_s, text, text_nospace, failed)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(recording_id, idx) DO UPDATE SET"
                "  start_s = excluded.start_s, end_s = excluded.end_s,"
                "  text = CASE WHEN excluded.failed THEN segments.text ELSE excluded.text END,"
                "  text_nospace = CASE WHEN excluded.failed THEN segments.text_nospace"
                "   ELSE excluded.text_nospace END,"
                "  text_fixed = CASE WHEN excluded.failed THEN segments.text_fixed ELSE NULL END,"
                "  fixed_nospace = CASE WHEN excluded.failed THEN segments.fixed_nospace"
                "   ELSE NULL END,"
                "  failed = CASE WHEN excluded.failed THEN COALESCE(segments.failed, 0) + 1"
                "   ELSE 0 END",
                (rec_id, idx, start, end, text, squash(text), int(failed)),
            )
            if progress is not None:
                self._conn.execute(
                    "UPDATE recordings SET progress = ? WHERE id = ?", (progress, rec_id)
                )
            self._conn.commit()

    def next_failed_segment(self, max_tries: int = MAX_SEGMENT_TRIES) -> dict[str, Any] | None:
        """A piece of a finished recording that the STT engine failed on, newest first."""
        with self._lock:
            row = self._conn.execute(
                "SELECT s.recording_id, s.idx, s.start_s, s.end_s, s.failed, r.path"
                " FROM segments s JOIN recordings r ON r.id = s.recording_id"
                " WHERE s.failed > 0 AND s.failed < ? AND r.status = ?"
                " ORDER BY r.started_at DESC, s.idx ASC LIMIT 1",
                (max_tries, STATUS_DONE),
            ).fetchone()
        return dict(row) if row else None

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
                " error = NULL, done_at = NULL, title = NULL, refined_at = NULL,"
                " refine_passes = NULL WHERE id = ?",
                (STATUS_PENDING, rec_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def retry_errors(self) -> int:
        """Queue failed recordings again and give failed pieces new tries.

        Returns how many recordings and pieces were put back.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE recordings SET status = ?, error = NULL WHERE status = ?",
                (STATUS_PENDING, STATUS_ERROR),
            )
            pieces = self._conn.execute(
                "UPDATE segments SET failed = 1 WHERE failed >= ?", (MAX_SEGMENT_TRIES,)
            )
            self._conn.commit()
            return cur.rowcount + pieces.rowcount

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
            refined = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE refined_at IS NOT NULL"
            ).fetchone()[0]
            failed = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE failed > 0"
            ).fetchone()[0]
            last = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, done_at"
                " FROM recordings WHERE status = ? ORDER BY done_at DESC LIMIT 1",
                (STATUS_DONE,),
            ).fetchone()
        return {
            "pending": counts.get(STATUS_PENDING, 0) + counts.get(STATUS_PROCESSING, 0),
            "done": counts.get(STATUS_DONE, 0),
            "error": counts.get(STATUS_ERROR, 0),
            "refined": int(refined),
            "failed_segments": int(failed),
            "current": dict(current) if current else None,
            "last": dict(last) if last else None,
        }

    def list_recordings(
        self,
        kind: str | None = None,
        limit: int = 200,
        offset: int = 0,
        date_from: date | None = None,
        date_to: date | None = None,
        name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Newest first, optionally filtered by kind, date range and file name / person / title."""
        where, args = _filters(kind, date_from, date_to, "")
        if name and name.strip():
            like = f"%{_like_escape(name.strip())}%"
            where.append(
                "(name LIKE ? ESCAPE '\\' OR who LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\')"
            )
            args += [like, like, like]
        sql = (
            "SELECT id, name, kind, who, started_at, duration, status, progress, error,"
            " title, refined_at FROM recordings"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def get_recording(self, rec_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, path, name, kind, who, started_at, duration, status, progress,"
                " title, refined_at, refine_passes FROM recordings WHERE id = ?",
                (rec_id,),
            ).fetchone()
        return dict(row) if row else None

    def transcript(self, rec_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self._conn.execute(
                    "SELECT idx, start_s, end_s, text, text_fixed, failed FROM segments"
                    " WHERE recording_id = ? ORDER BY idx",
                    (rec_id,),
                )
            ]

    def search(
        self,
        keyword: str,
        limit: int = 100,
        kind: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> list[dict[str, Any]]:
        """Segments whose raw or corrected text contains keyword, ignoring spaces. Newest first."""
        needle = squash(keyword)
        if not needle:
            return []
        like = f"%{_like_escape(needle)}%"
        where, args = _filters(kind, date_from, date_to, "r.")
        where.insert(0, "(s.text_nospace LIKE ? ESCAPE '\\' OR s.fixed_nospace LIKE ? ESCAPE '\\')")
        args = [like, like] + args
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.recording_id, s.idx, s.start_s, s.end_s,"
                " COALESCE(NULLIF(s.text_fixed, ''), s.text) AS text, s.text AS raw_text,"
                " r.name, r.kind, r.who, r.started_at, r.duration, r.title,"
                " (SELECT COALESCE(NULLIF(p.text_fixed, ''), p.text) FROM segments p"
                "   WHERE p.recording_id = s.recording_id AND p.idx = s.idx - 1) AS prev_text,"
                " (SELECT COALESCE(NULLIF(n.text_fixed, ''), n.text) FROM segments n"
                "   WHERE n.recording_id = s.recording_id AND n.idx = s.idx + 1) AS next_text"
                " FROM segments s JOIN recordings r ON r.id = s.recording_id"
                " WHERE " + " AND ".join(where) +
                " ORDER BY r.started_at DESC, s.idx ASC LIMIT ?",
                [*args, limit],
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- refine step (title + corrected text, written by an outside helper) ----

    def refine_queue(self, limit: int = 20) -> dict[str, Any]:
        """Transcribed recordings without a title yet, newest first, with their size in characters."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT r.id, r.name, r.kind, r.who, r.started_at, r.duration,"
                " (SELECT COUNT(*) FROM segments s WHERE s.recording_id = r.id) AS segments,"
                " (SELECT COALESCE(SUM(LENGTH(s.text)), 0) FROM segments s"
                "   WHERE s.recording_id = r.id) AS chars"
                " FROM recordings r WHERE r.status = ? AND r.refined_at IS NULL"
                " ORDER BY r.started_at DESC, r.id DESC LIMIT ?",
                (STATUS_DONE, limit),
            ).fetchall()
            left = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE status = ? AND refined_at IS NULL",
                (STATUS_DONE,),
            ).fetchone()[0]
        return {"recordings": [dict(r) for r in rows], "remaining": int(left)}

    def set_refined(
        self, rec_id: int, title: str, fixes: list[tuple[int, str | None]], passes: int | None = None
    ) -> int | None:
        """Store the title and corrected segment texts. Raw text is never changed.

        A fix equal to the raw text (or empty) clears the correction. A fix of None hides
        the line (Whisper sometimes invents a sentence during silence); it is stored as ''.
        Returns how many segments now carry a correction, or None for an unknown recording.
        """
        title = " ".join(title.split())[:MAX_TITLE]
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM recordings WHERE id = ?", (rec_id,)).fetchone():
                return None
            raw = {
                row["idx"]: row["text"]
                for row in self._conn.execute(
                    "SELECT idx, text FROM segments WHERE recording_id = ?", (rec_id,)
                )
            }
            for idx, text in fixes:
                if idx not in raw:
                    continue
                if text is None:
                    fixed: str | None = ""  # hidden line
                else:
                    text = text.strip()
                    fixed = None if not text or text == raw[idx].strip() else text
                self._conn.execute(
                    "UPDATE segments SET text_fixed = ?, fixed_nospace = ?"
                    " WHERE recording_id = ? AND idx = ?",
                    (fixed, squash(fixed) if fixed else None, rec_id, idx),
                )
            self._conn.execute(
                "UPDATE recordings SET title = ?, refined_at = ?, refine_passes = ? WHERE id = ?",
                (title or None, datetime.now().isoformat(timespec="seconds"), passes, rec_id),
            )
            count = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE recording_id = ? AND text_fixed IS NOT NULL",
                (rec_id,),
            ).fetchone()[0]
            self._conn.commit()
        return int(count)

    def clear_refined(self, rec_id: int) -> bool:
        """Drop title and corrections so the recording is refined again."""
        with self._lock:
            self._conn.execute(
                "UPDATE segments SET text_fixed = NULL, fixed_nospace = NULL WHERE recording_id = ?",
                (rec_id,),
            )
            cur = self._conn.execute(
                "UPDATE recordings SET title = NULL, refined_at = NULL, refine_passes = NULL"
                " WHERE id = ?",
                (rec_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0


def _filters(
    kind: str | None, date_from: date | None, date_to: date | None, prefix: str
) -> tuple[list[str], list[Any]]:
    """WHERE parts for kind and an inclusive local date range on started_at."""
    where: list[str] = []
    args: list[Any] = []
    if kind:
        where.append(f"{prefix}kind = ?")
        args.append(kind)
    if date_from:
        where.append(f"{prefix}started_at >= ?")
        args.append(date_from.isoformat())
    if date_to:
        where.append(f"{prefix}started_at < ?")
        args.append((date_to + timedelta(days=1)).isoformat())
    return where, args
