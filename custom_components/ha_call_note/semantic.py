"""Meaning search: find recordings by what they were about, not by exact words.

The text is turned into vectors by an embedding server the owner runs on
their own network (any server that answers the OpenAI '/v1/embeddings'
format). Nothing here loads a model. The vectors live in their own file next
to the notes database: they can always be made again, so they are kept out of
its backups.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from typing import Any

import numpy as np

MAX_HITS = 60
# Meaning search asks the re-scoring server about this many pieces of text ...
DENSE_CANDIDATES = 50  # ... the closest in meaning
WORD_CANDIDATES = 40  # ... recordings that contain words of the question
DOC_CHARS = 600
# Re-scored relevance runs from 0 to 1. Below MIN_SCORE a recording is not about
# the question; from STRONG_SCORE on it clearly is.
MIN_SCORE = 0.05
STRONG_SCORE = 0.3
MAX_RESULTS = 30
ROUGH_RESULTS = 20  # shown when there is no re-scoring server
RERANK_TIMEOUT = 180
CONNECT_TIMEOUT = 5  # a machine that is switched off must not keep a search waiting
EMBED_TIMEOUT = 120  # seconds for one request to the embedding server


def pack(vector: Any) -> bytes:
    """A unit vector as half-precision bytes."""
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm:
        arr = arr / norm
    return arr.astype(np.float16).tobytes()


class VectorStore:
    """One SQLite file with a vector per chunk of text."""

    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS vectors (recording_id INTEGER NOT NULL, chunk INTEGER NOT NULL,"
            " idx INTEGER, start_s REAL, vec BLOB NOT NULL, PRIMARY KEY (recording_id, chunk))"
        )
        self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        self._conn.commit()
        self._matrix: np.ndarray | None = None
        self._rows: list[tuple[int, int | None, float | None]] = []

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def model(self) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
        return row[0] if row else None

    def reset(self, model: str) -> None:
        """Start over for another model: its vectors cannot be compared with the old ones."""
        with self._lock:
            self._conn.execute("DELETE FROM vectors")
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES ('model', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (model,),
            )
            self._conn.commit()
            self._matrix = None

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(DISTINCT recording_id) FROM vectors").fetchone()[0])

    def save(self, rec_id: int, rows: list[tuple[int | None, float | None, bytes]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM vectors WHERE recording_id = ?", (rec_id,))
            self._conn.executemany(
                "INSERT INTO vectors (recording_id, chunk, idx, start_s, vec) VALUES (?, ?, ?, ?, ?)",
                [(rec_id, i, idx, start, vec) for i, (idx, start, vec) in enumerate(rows)],
            )
            self._conn.commit()
            self._matrix = None

    def drop(self, rec_ids: list[int]) -> None:
        with self._lock:
            self._conn.executemany("DELETE FROM vectors WHERE recording_id = ?", [(i,) for i in rec_ids])
            self._conn.commit()
            self._matrix = None

    def _load(self) -> None:
        """Caller holds the lock."""
        rows = self._conn.execute("SELECT recording_id, idx, start_s, vec FROM vectors").fetchall()
        sizes = {len(r[3]) for r in rows}
        if len(sizes) != 1:  # empty, or vectors of different models mixed up
            self._matrix, self._rows = np.zeros((0, 1), dtype=np.float16), []
            return
        self._rows = [(r[0], r[1], r[2]) for r in rows]
        self._matrix = np.frombuffer(b"".join(r[3] for r in rows), dtype=np.float16).reshape(len(rows), -1)

    def _scores(self, query: Any) -> tuple[Any, list[tuple[int, int | None, float | None]]] | None:
        vec = np.frombuffer(pack(query), dtype=np.float16).astype(np.float32)
        with self._lock:
            if self._matrix is None:
                self._load()
            matrix, rows = self._matrix, self._rows
        if not rows or matrix.shape[1] != vec.shape[0]:
            return None
        scores = np.empty(len(rows), dtype=np.float32)
        for start in range(0, len(rows), 4096):  # in blocks: no full float32 copy
            scores[start : start + 4096] = matrix[start : start + 4096].astype(np.float32) @ vec
        return scores, rows

    def nearest(self, query: Any, limit: int, per_recording: int = 2) -> list[dict[str, Any]]:
        """The chunks closest in meaning, best first, at most a few per recording."""
        found = self._scores(query)
        if found is None:
            return []
        scores, rows = found
        out: list[dict[str, Any]] = []
        taken: dict[int, int] = {}
        for pos in np.argsort(-scores)[: limit * 6]:
            rec_id, idx, start_s = rows[int(pos)]
            if taken.get(rec_id, 0) >= per_recording:
                continue
            taken[rec_id] = taken.get(rec_id, 0) + 1
            out.append({"recording_id": rec_id, "score": round(float(scores[int(pos)]), 4), "idx": idx, "start_s": start_s})
            if len(out) >= limit:
                break
        return out

    def search(self, query: Any, limit: int = MAX_HITS) -> list[dict[str, Any]]:
        """The recordings closest in meaning, best first: for each one its best
        chunk (where to start listening) and the score."""
        found = self._scores(query)
        if found is None:
            return []
        scores, rows = found
        best: dict[int, tuple[float, int | None, float | None]] = {}
        for pos in np.argsort(-scores)[: limit * 8]:
            rec_id, idx, start_s = rows[int(pos)]
            if rec_id not in best:
                best[rec_id] = (float(scores[int(pos)]), idx, start_s)
                if len(best) >= limit:
                    break
        return [
            {"recording_id": rec_id, "score": round(score, 4), "idx": idx, "start_s": start_s}
            for rec_id, (score, idx, start_s) in best.items()
        ]


def valid_url(url: str | None) -> bool:
    return bool(url) and url.startswith(("http://", "https://")) and len(url) < 500


async def embed(hass: Any, url: str, model: str, texts: list[str], kind: str) -> list[list[float]]:
    """Ask the embedding server for one vector per text. kind is 'query' or
    'document' (some models want to know; servers that do not care ignore it)."""
    import aiohttp  # noqa: PLC0415

    from homeassistant.helpers.aiohttp_client import async_get_clientsession  # noqa: PLC0415

    session = async_get_clientsession(hass)
    async with session.post(
        url,
        json={"model": model, "input": texts, "input_type": kind},
        timeout=aiohttp.ClientTimeout(total=EMBED_TIMEOUT, connect=CONNECT_TIMEOUT),
    ) as response:
        response.raise_for_status()
        data = await response.json()
    items = sorted(data["data"], key=lambda item: item.get("index", 0))
    vectors = [item["embedding"] for item in items]
    if len(vectors) != len(texts):
        raise ValueError("the embedding server answered with a different number of vectors")
    return vectors


async def rerank(hass: Any, url: str, query: str, documents: list[str]) -> list[float]:
    """Ask the re-scoring server how well each text answers the query (0 to 1)."""
    import aiohttp  # noqa: PLC0415

    from homeassistant.helpers.aiohttp_client import async_get_clientsession  # noqa: PLC0415

    session = async_get_clientsession(hass)
    async with session.post(
        url,
        json={"query": query, "documents": documents},
        timeout=aiohttp.ClientTimeout(total=RERANK_TIMEOUT, connect=CONNECT_TIMEOUT),
    ) as response:
        response.raise_for_status()
        data = await response.json()
    scores = [0.0] * len(documents)
    for item in data["results"]:
        scores[int(item["index"])] = float(item["relevance_score"])
    return scores


def pick_chunks(chunks: list[dict[str, Any]], words: list[str], limit: int = 2) -> list[dict[str, Any]]:
    """The chunks of one recording that contain the most words of the question."""
    scored = []
    for chunk in chunks:
        flat = "".join(chunk["text"].split())
        count = sum(1 for word in words if word in flat)
        if count:
            scored.append((count, chunk))
    scored.sort(key=lambda item: -item[0])
    return [chunk for _, chunk in scored[:limit]]


def strength(score: float) -> str:
    return "high" if score >= STRONG_SCORE else "mid" if score >= MIN_SCORE else "low"


def vectors_path(backup_dir: str) -> str:
    """vectors.db next to notes.db (backup_dir is the 'backups' folder beside it)."""
    return os.path.join(os.path.dirname(backup_dir), "vectors.db")
