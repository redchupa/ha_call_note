"""Background work: scan folders, then transcribe one segment at a time."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
import json
import logging
import time
from typing import Any

import aiohttp

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.stt import (
    AudioBitRates,
    AudioChannels,
    AudioCodecs,
    AudioFormats,
    AudioSampleRates,
    SpeechMetadata,
    SpeechResultState,
    async_get_speech_to_text_entity,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from . import audio, power
from .const import (
    AUDIO_EXTENSIONS,
    CONF_ACTIVE_END,
    CONF_ACTIVE_START,
    CONF_EMBED_MODEL,
    CONF_EMBED_URL,
    CONF_RERANK_URL,
    CONF_FALLBACK_STT,
    CONF_POWER_OFF_URL,
    CONF_WAKE_MAC,
    CONF_FOLDERS,
    CONF_LANGUAGE,
    CONF_PURGE_DAYS,
    CONF_SCAN_INTERVAL,
    CONF_STT_ENTITY,
    DEFAULT_ACTIVE_END,
    DEFAULT_ACTIVE_START,
    DEFAULT_EMBED_MODEL,
    MIN_PURGE_DAYS,
    DEFAULT_LANGUAGE,
    DEFAULT_SCAN_INTERVAL,
    EVENT_TRANSCRIBED,
    SIGNAL_UPDATED,
)
from .db import MISSING_ERROR, NoteDB
from .filename_parser import parse_filename
from .scanner import delete_file, scan_folders, sizes, storage_problem, unsafe_folder

_LOGGER = logging.getLogger(__name__)

STABLE_WAIT = 20  # seconds between the two size checks of a new file
STT_RETRIES = 3
STT_DOWN_PAUSE = 300  # seconds to wait when the STT engine keeps failing
RETRY_FAIL_PAUSE = 120  # seconds to wait after a failed piece failed again
CHUNK_BYTES = 8192
STT_TIMEOUT = 180  # seconds for one piece; an engine that was cut off never answers
PROBE_TIMEOUT = 20
FALLBACK_AFTER = 900  # seconds the chosen engine must be off before the stand-in is used
FALLBACK_DAYS = 7  # the stand-in only does recordings this recent; older ones wait
AUDIO_FAILS_IN_ROW = 5  # so many unreadable files in a row: something else is wrong


def parse_folders(raw: str) -> list[str]:
    """One folder per line in the config flow."""
    return [line.strip() for line in raw.splitlines() if line.strip()]


def in_active_window(hour: int, start: int, end: int) -> bool:
    """True when work is allowed at this hour. start == end means always."""
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


class CallNoteEngine:
    """Owns the scan loop and the single transcription worker."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, db: NoteDB) -> None:
        self.hass = hass
        self.entry = entry
        self.db = db
        conf = {**entry.data, **entry.options}
        self.stt_entity_id: str = conf[CONF_STT_ENTITY]
        self.fallback_entity_id: str | None = conf.get(CONF_FALLBACK_STT) or None
        if self.fallback_entity_id == self.stt_entity_id:
            self.fallback_entity_id = None
        # A folder that must never be watched is dropped even if an old setting has it.
        self.folders = [
            f for f in parse_folders(conf[CONF_FOLDERS]) if not unsafe_folder(f, hass.config.config_dir)
        ]
        self.language: str = conf.get(CONF_LANGUAGE, DEFAULT_LANGUAGE)
        self.scan_interval = int(conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)) * 60
        self.active_start = int(conf.get(CONF_ACTIVE_START, DEFAULT_ACTIVE_START))
        self.active_end = int(conf.get(CONF_ACTIVE_END, DEFAULT_ACTIVE_END))
        self.purge_days = int(conf.get(CONF_PURGE_DAYS) or 0)
        self.embed_url: str = (conf.get(CONF_EMBED_URL) or "").strip()
        self.embed_model: str = (conf.get(CONF_EMBED_MODEL) or DEFAULT_EMBED_MODEL).strip()
        self.rerank_url: str = (conf.get(CONF_RERANK_URL) or "").strip()
        if not self.rerank_url.startswith(("http://", "https://")):
            self.rerank_url = ""
        self.vectors: Any | None = None  # semantic.VectorStore once meaning search is on
        self._embed_warned = False
        self._wake = asyncio.Event()
        self._scan_lock = asyncio.Lock()
        self._down_since: datetime | None = None  # the chosen engine stopped answering then
        self._last_probe_dead = False
        self._down_warned = False
        self._storage_down = False  # the recording folder could not be read
        self._audio_failures = 0
        # Optional: switch the machine with the chosen engine on when work waits
        # for it, and off again when the work is done (only if we switched it on).
        self.wake_mac: str = power.clean_mac(conf.get(CONF_WAKE_MAC))
        self.power_off_url: str = (conf.get(CONF_POWER_OFF_URL) or "").strip()
        if not self.power_off_url.startswith(("http://", "https://")):
            self.power_off_url = ""
        self._power = power.Plan(can_off=bool(self.power_off_url))
        self._gave_up_warned = False

    # ---- lifecycle ----------------------------------------------------

    def start(self) -> None:
        self.entry.async_create_background_task(
            self.hass, self._scan_loop(), "ha_call_note scan"
        )
        self.entry.async_create_background_task(
            self.hass, self._worker_loop(), "ha_call_note worker"
        )
        if self.embed_url.startswith(("http://", "https://")):
            self.entry.async_create_background_task(
                self.hass, self._embed_loop(), "ha_call_note embed"
            )
        if self.wake_mac:
            self.entry.async_create_background_task(
                self.hass, self._power_loop(), "ha_call_note power"
            )

    def wake(self) -> None:
        self._wake.set()

    def _notify(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    # ---- scanning -------------------------------------------------------

    async def _scan_loop(self) -> None:
        while True:
            try:
                await self.async_scan()
            except Exception:  # keep the loop alive whatever one scan does
                _LOGGER.exception("Folder scan failed")
            try:
                swept = await self.hass.async_add_executor_job(self.db.sweep_empty)
                if swept:
                    _LOGGER.info("Put %d recordings with nothing said in them away", swept)
            except Exception:
                _LOGGER.exception("Putting silent recordings away failed")
            try:
                # Once a day: a copy of the database (titles, corrections, memos).
                if await self.hass.async_add_executor_job(self.db.backup):
                    _LOGGER.info("Wrote today's backup of the notes database")
                if await self.hass.async_add_executor_job(self.db.keep_backup_if_redo):
                    _LOGGER.info("Kept a copy of the notes database from before the re-transcription")
            except Exception:
                _LOGGER.exception("Backup of the notes database failed")
            try:
                await self._purge()
            except Exception:
                _LOGGER.exception("Emptying the put-away box failed")
            await asyncio.sleep(self.scan_interval)

    async def _purge(self) -> None:
        """The owner's option: delete the audio of recordings that were put away
        long enough ago. Off unless a number of days is set. Transcripts stay."""
        if self.purge_days < MIN_PURGE_DAYS or self._storage_down:
            return
        rows = await self.hass.async_add_executor_job(self.db.purgeable_audio, self.purge_days)
        count = 0
        for row in rows:
            freed = await self.hass.async_add_executor_job(delete_file, row["path"], self.folders)
            if not freed:  # refused, failed, or not there (the folder may be unmounted)
                continue
            await self.hass.async_add_executor_job(self.db.mark_audio_deleted, row["id"])
            count += 1
        if count:
            _LOGGER.info(
                "Deleted %d audio files put away more than %d days ago (option set by the owner)",
                count, self.purge_days,
            )
            self._notify()

    # ---- meaning search ---------------------------------------------------

    async def _embed_loop(self) -> None:
        """Make vectors for finished recordings with the owner's embedding server."""
        try:
            from . import semantic  # noqa: PLC0415  (needs numpy)
        except ImportError:
            _LOGGER.warning("Meaning search is off: numpy is not available")
            return
        path = semantic.vectors_path(self.db.backup_dir)
        store = await self.hass.async_add_executor_job(semantic.VectorStore, path)
        self.entry.async_on_unload(store.close)
        if await self.hass.async_add_executor_job(store.model) != self.embed_model:
            await self.hass.async_add_executor_job(store.reset, self.embed_model)
            await self.hass.async_add_executor_job(self.db.reset_embedded)
        elif await self.hass.async_add_executor_job(store.count) == 0:
            await self.hass.async_add_executor_job(self.db.reset_embedded)
        self.vectors = store
        while True:
            try:
                queue = await self.hass.async_add_executor_job(self.db.embed_queue, self.embed_model)
                if not queue:
                    await asyncio.sleep(300)
                    continue
                for rec in queue:
                    chunks = rec["chunks"]
                    rows = []
                    if chunks:
                        vectors = await semantic.embed(
                            self.hass, self.embed_url, self.embed_model,
                            [c["text"] for c in chunks], "document",
                        )
                        rows = [
                            (c["idx"], c["start_s"], semantic.pack(v)) for c, v in zip(chunks, vectors)
                        ]
                    await self.hass.async_add_executor_job(store.save, rec["id"], rows)
                    await self.hass.async_add_executor_job(self.db.mark_embedded, rec["id"], self.embed_model)
                    self._power.used(time.monotonic())
                    await asyncio.sleep(0.2)
                if self._embed_warned:
                    self._embed_warned = False
                    _LOGGER.warning("The embedding server answers again")
            except asyncio.CancelledError:
                raise
            except Exception as err:  # the server is on another machine and may be off
                if not self._embed_warned:
                    self._embed_warned = True
                    _LOGGER.warning(
                        "The embedding server does not answer (%s); meaning search waits", type(err).__name__
                    )
                await asyncio.sleep(300)

    async def semantic_search(self, query: str, **filters: Any) -> dict[str, Any]:
        """Recordings about what the query asks, best first, that pass the filters.

        Candidates come from two sides: the chunks closest in meaning, and the
        recordings that contain words of the question. With a re-scoring server
        each candidate is then scored against the question and the unrelated
        ones are dropped; without one the answer is a rough order only.
        """
        if self.vectors is None:
            return {"recordings": [], "reranked": False}
        from . import semantic  # noqa: PLC0415
        from .db import meaning_query, meaning_words  # noqa: PLC0415

        job = self.hass.async_add_executor_job
        question = meaning_query(query)
        words = meaning_words(question)
        # The servers are on another machine that may be switched off. The search
        # then still answers, with what this machine can do alone: the recordings
        # that contain the words of the question.
        offline: str | None = None
        try:
            vector = (await semantic.embed(self.hass, self.embed_url, self.embed_model, [question], "query"))[0]
            near = await job(self.vectors.nearest, vector, semantic.DENSE_CANDIDATES * 8)
            self._power.used(time.monotonic())
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.debug("Meaning search without the embedding server: %s", type(err).__name__)
            near, offline = [], "embed"
        worded = await job(self.db.word_candidates, words, semantic.WORD_CANDIDATES * 4)
        ids = list(dict.fromkeys([h["recording_id"] for h in near] + [w["recording_id"] for w in worded]))
        rows = await job(lambda: self.db.recordings_by_id(ids, **filters))
        near = [h for h in near if h["recording_id"] in rows][: semantic.DENSE_CANDIDATES]
        worded = [w for w in worded if w["recording_id"] in rows][: semantic.WORD_CANDIDATES]

        def rough() -> dict[str, Any]:
            order: dict[int, dict[str, Any]] = {}
            for w in worded:  # recordings that say the words first, then the closest in meaning
                order.setdefault(w["recording_id"], {"score": None, "idx": None, "start_s": None})
            for h in near:
                entry = order.setdefault(h["recording_id"], h)
                if entry.get("score") is None:
                    entry.update(score=h["score"], idx=h["idx"], start_s=h["start_s"])
            picked = list(order.items())[: semantic.ROUGH_RESULTS]
            return {
                "recordings": [{**rows[rec_id], **hit, "recording_id": rec_id, "strength": None} for rec_id, hit in picked],
                "reranked": False,
                "offline": offline,
            }

        if not self.rerank_url or offline:
            return rough()

        wanted = list(dict.fromkeys([h["recording_id"] for h in near] + [w["recording_id"] for w in worded]))
        chunks = await job(self.db.chunks_for, wanted)
        candidates: list[tuple[int, dict[str, Any]]] = []
        seen: set[tuple[int, int | None]] = set()

        def add(rec_id: int, chunk: dict[str, Any]) -> None:
            if (rec_id, chunk["idx"]) not in seen:
                seen.add((rec_id, chunk["idx"]))
                candidates.append((rec_id, chunk))

        for h in near:
            for chunk in chunks.get(h["recording_id"], ()):
                if chunk["idx"] == h["idx"]:
                    add(h["recording_id"], chunk)
                    break
        for w in worded:
            for chunk in semantic.pick_chunks(chunks.get(w["recording_id"], []), w["words"]):
                add(w["recording_id"], chunk)
        if not candidates:
            return {"recordings": [], "reranked": True}
        try:
            scores = await semantic.rerank(
                self.hass, self.rerank_url, question, [chunk["text"][: semantic.DOC_CHARS] for _, chunk in candidates]
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.debug("Meaning search without the re-scoring server: %s", type(err).__name__)
            offline = "rerank"
            return rough()
        best: dict[int, tuple[float, dict[str, Any]]] = {}
        for (rec_id, chunk), score in zip(candidates, scores):
            if rec_id not in best or score > best[rec_id][0]:
                best[rec_id] = (score, chunk)
        ranked = sorted(best.items(), key=lambda item: -item[1][0])
        kept = [item for item in ranked if item[1][0] >= semantic.MIN_SCORE][: semantic.MAX_RESULTS]
        return {
            "recordings": [
                {
                    **rows[rec_id], "recording_id": rec_id, "score": round(score, 4),
                    "idx": chunk["idx"], "start_s": chunk["start_s"], "strength": semantic.strength(score),
                }
                for rec_id, (score, chunk) in kept
            ],
            "reranked": True,
        }

    async def async_scan(self) -> int:
        """Register new, fully uploaded files. Returns how many were added."""
        async with self._scan_lock:
            found = await self.hass.async_add_executor_job(
                scan_folders, self.folders, AUDIO_EXTENSIONS
            )
            known = await self.hass.async_add_executor_job(self.db.known_paths)
            if found:
                self._storage_down = False
                back = await self.hass.async_add_executor_job(self.db.requeue_found, list(found))
                if back:
                    _LOGGER.info("%d recording(s) whose file was missing are back in the queue", back)
                    self.wake()
            # A sync app may upload a file again that the owner deleted here.
            gone = await self.hass.async_add_executor_job(self.db.deleted_paths)
            for path in gone.intersection(found):
                await self.hass.async_add_executor_job(delete_file, path, self.folders)
            new = {p: f for p, f in found.items() if p not in known}
            failed = await self.hass.async_add_executor_job(self.db.failed_sizes)
            changed = {p: found[p] for p, size in failed.items() if p in found and found[p].size != size}
            if not new and not changed:
                return 0
            # A file still being uploaded keeps growing: check its size twice.
            await asyncio.sleep(STABLE_WAIT)
            now_sizes = await self.hass.async_add_executor_job(sizes, [*new, *changed])
            settled = {p: f.size for p, f in changed.items() if now_sizes.get(p) == f.size}
            again = await self.hass.async_add_executor_job(self.db.requeue_changed, settled)
            if again:
                _LOGGER.info("%d recording(s) that failed have a new file and are back in the queue", again)
                self._notify()
                self.wake()
            added = 0
            for path, file in new.items():
                if now_sizes.get(path) != file.size:
                    continue
                mtime = datetime.fromtimestamp(file.mtime)
                parsed = parse_filename(file.name, mtime)
                await self.hass.async_add_executor_job(
                    self.db.add_recording,
                    path,
                    file.name,
                    file.size,
                    parsed.kind,
                    parsed.who,
                    parsed.started_at,
                )
                added += 1
            if added:
                _LOGGER.info("Queued %d new recording(s)", added)
                self._notify()
                self.wake()
            return added

    # ---- transcription ----------------------------------------------------

    def _allowed_now(self) -> bool:
        return in_active_window(dt_util.now().hour, self.active_start, self.active_end)

    # ---- is the engine there? ----------------------------------------------

    def status(self) -> dict[str, Any]:
        """For the panel: 'ok', 'down' (waiting for the engine), 'fallback' (the
        stand-in engine does recent recordings) or 'storage' (folder unreadable)."""
        if self._storage_down:
            state = "storage"
        elif self._down_since is None:
            state = "ok"
        else:
            state = "fallback" if self._fallback_ready() else "down"
        since = self._down_since.isoformat(timespec="seconds") if self._down_since else None
        if state in ("down", "fallback") and self.wake_mac:
            now = time.monotonic()
            if self._power.waking(now):
                # Once the stand-in works, say so: packets still go out, but
                # "switching on" would hide that recordings are being done.
                if state == "down":
                    state = "waking"
            elif self._power.asleep:
                state = "asleep"
        return {
            "state": state,
            "since": since,
            "auto_power": bool(self.wake_mac),
            "semantic": self.vectors is not None,
            "purge_days": self.purge_days if self.purge_days >= MIN_PURGE_DAYS else 0,
        }

    def _down_seconds(self) -> float:
        if self._down_since is None:
            return 0.0
        return (dt_util.utcnow() - self._down_since).total_seconds()

    def _mark_down(self) -> None:
        if self._down_since is None:
            self._down_since = dt_util.utcnow()
            self._notify()

    def _fallback_ready(self) -> bool:
        if self.fallback_entity_id is None or self._down_seconds() < FALLBACK_AFTER:
            return False
        if self.wake_mac and self._allowed_now():
            # The machine is being switched on: the stand-in only steps in when
            # that has not worked for as long.
            return self._power.waited(time.monotonic()) >= FALLBACK_AFTER
        return True

    async def _pause_down(self) -> None:
        """Wait before asking the engine again. Short at first: right after a
        restart the entity is simply not loaded yet."""
        long_down = self._down_seconds() >= 120
        if self.wake_mac and (self._power.asleep or self._power.waking(time.monotonic())):
            # Off on purpose, or just switched on: no warning, and ask again soon.
            await asyncio.sleep(30)
            return
        if long_down and not self._down_warned:
            self._down_warned = True
            _LOGGER.warning(
                "The STT engine %s does not answer; recordings wait until it is back",
                self.stt_entity_id,
            )
        await asyncio.sleep(STT_DOWN_PAUSE if long_down else 30)

    # ---- switching the engine's machine on and off ---------------------------

    async def _power_loop(self) -> None:
        job = self.hass.async_add_executor_job
        self._power.woke = await job(power.load_woke, self.db.backup_dir)
        self._power.used(time.monotonic())
        while True:
            await asyncio.sleep(60)
            try:
                await self._power_tick()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # never let this loop die
                _LOGGER.debug("Power check failed: %s", type(err).__name__)

    async def _power_tick(self) -> None:
        job = self.hass.async_add_executor_job
        plan = self._power
        work = not self._storage_down and (
            await job(self.db.next_job) is not None or await job(self.db.next_redo) is not None
        )
        was_woke, was_asleep = plan.woke, plan.asleep
        now = time.monotonic()
        action = plan.tick(now, self._down_since is not None, work, self._allowed_now())
        if action == "wake":
            await job(power.send_magic, self.wake_mac)
            _LOGGER.info("Work waits for the engine: sent a wake-up packet (try %s)", plan.tries)
            self._notify()
        elif action == "off":
            status = await self._ask_off()
            if plan.off_result(status):
                _LOGGER.info("The work is done: asked the engine's machine to switch off")
                self._mark_down()
            else:
                _LOGGER.info("The engine's machine is in use or refused (%s): left on", status)
            self._notify()
        if plan.gave_up and not self._gave_up_warned:
            self._gave_up_warned = True
            _LOGGER.warning(
                "The engine's machine did not come on after %s wake-up packets; trying again later",
                power.WAKE_TRIES,
            )
        elif not plan.gave_up:
            self._gave_up_warned = False
        if plan.woke != was_woke:
            await job(power.save_woke, self.db.backup_dir, plan.woke)
        if plan.asleep != was_asleep:
            self._notify()
        if self._down_since is not None and plan.waking(now):
            self._nudge_engine()

    async def _ask_off(self) -> int | None:
        """The status of the request to switch off; None when nobody answered."""
        try:
            async with async_get_clientsession(self.hass).post(
                self.power_off_url, json={}, timeout=aiohttp.ClientTimeout(total=15, connect=5)
            ) as resp:
                return resp.status
        except (aiohttp.ClientError, TimeoutError, OSError):
            return None

    def _nudge_engine(self) -> None:
        """Home Assistant retries an integration whose server was off only now
        and then: once the machine is coming up, ask it to try at once."""
        if async_get_speech_to_text_entity(self.hass, self.stt_entity_id) is None:
            found = er.async_get(self.hass).async_get(self.stt_entity_id)
            owner = (
                self.hass.config_entries.async_get_entry(found.config_entry_id)
                if found is not None and found.config_entry_id
                else None
            )
            if owner is not None and owner.state is ConfigEntryState.SETUP_RETRY:
                self.hass.async_create_task(self.hass.config_entries.async_reload(owner.entry_id))
        self.wake()

    async def _primary(self) -> Any | None:
        """The chosen engine's entity when it answers, else None."""
        entity = async_get_speech_to_text_entity(self.hass, self.stt_entity_id)
        if entity is None:
            self._mark_down()
            return None
        if self._down_since is None:
            return entity
        if not await self._engine_alive(entity, self._metadata()):
            return None
        if self._down_warned:
            _LOGGER.warning("The STT engine %s answers again", self.stt_entity_id)
        self._down_since = None
        self._down_warned = False
        self._notify()
        return entity

    async def _engine_for(self, job: dict[str, Any]) -> tuple[str, Any] | None:
        """Which engine transcribes this recording now: the chosen one, or, when
        that has been off for a while and the recording is recent, the stand-in."""
        entity = await self._primary()
        if entity is not None:
            return self.stt_entity_id, entity
        if not self._fallback_ready():
            return None
        try:
            recent = datetime.fromisoformat(str(job["started_at"])) >= datetime.now() - timedelta(
                days=FALLBACK_DAYS
            )
        except ValueError:
            recent = False
        if not recent:
            return None
        stand_in = async_get_speech_to_text_entity(self.hass, self.fallback_entity_id)
        if stand_in is None or not stand_in.check_metadata(self._metadata()):
            return None
        return self.fallback_entity_id, stand_in

    async def _audio_failed(self, rec_id: int, path: str, err: Exception) -> None:
        """A recording's file could not be read. When the whole folder is gone
        (network share not mounted) nothing is marked: everything waits."""
        reason = await self.hass.async_add_executor_job(storage_problem, path, self.folders)
        if reason == "storage":
            if not self._storage_down:
                self._storage_down = True
                _LOGGER.warning("A recording folder cannot be read; recordings wait until it is back")
                self._notify()
            await asyncio.sleep(STT_DOWN_PAUSE)
            return
        await self.hass.async_add_executor_job(
            self.db.fail, rec_id, MISSING_ERROR if reason == "missing" else str(err)
        )
        self._notify()
        if reason is None:
            self._audio_failures += 1
            if self._audio_failures >= AUDIO_FAILS_IN_ROW:
                self._audio_failures = 0
                _LOGGER.warning(
                    "%d recordings in a row could not be decoded; pausing before the next",
                    AUDIO_FAILS_IN_ROW,
                )
                await asyncio.sleep(STT_DOWN_PAUSE * 2)

    # ---- the worker ----------------------------------------------------------

    async def _worker_loop(self) -> None:
        while True:
            try:
                if not self._allowed_now():
                    await asyncio.sleep(300)
                    continue
                job = await self.hass.async_add_executor_job(self.db.next_job)
                redo = await self.hass.async_add_executor_job(self.db.next_redo)
                # Newest first, whether it was never transcribed or is being redone.
                # Redoing needs the chosen engine: while it is off, new recordings go first.
                if redo is not None and (
                    job is None
                    or (self._down_since is None and redo["started_at"] > job["started_at"])
                ):
                    await self._redo(redo)
                    continue
                if job is None:
                    # Queue empty: give pieces the STT engine failed on another try.
                    piece = await self.hass.async_add_executor_job(self.db.next_failed_segment)
                    if piece is not None:
                        await self._retry_piece(piece)
                        continue
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=600)
                    except TimeoutError:
                        pass
                    continue
                await self._process(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.exception("Transcription worker error")
                await asyncio.sleep(60)

    def _metadata(self) -> SpeechMetadata:
        return SpeechMetadata(
            language=self.language,
            format=AudioFormats.WAV,
            codec=AudioCodecs.PCM,
            bit_rate=AudioBitRates.BITRATE_16,
            sample_rate=AudioSampleRates.SAMPLERATE_16000,
            channel=AudioChannels.CHANNEL_MONO,
        )

    async def _process(self, job: dict[str, Any]) -> None:
        rec_id: int = job["id"]
        picked = await self._engine_for(job)
        if picked is None:
            await self._pause_down()
            return
        engine_id, entity = picked
        metadata = self._metadata()
        if not entity.check_metadata(metadata):
            await self.hass.async_add_executor_job(
                self.db.fail,
                rec_id,
                f"{engine_id} does not accept {self.language} 16 kHz PCM",
            )
            self._notify()
            return
        stand_in = engine_id != self.stt_entity_id
        if stand_in:
            await self.hass.async_add_executor_job(self.db.set_engine, rec_id, engine_id)

        ffmpeg = get_ffmpeg_manager(self.hass).binary
        if job["plan"]:
            plan = [tuple(p) for p in json.loads(job["plan"])]
        else:
            try:
                duration, silences = await audio.analyze(ffmpeg, job["path"])
            except (audio.AudioError, OSError) as err:
                await self._audio_failed(rec_id, job["path"], err)
                return
            plan = audio.plan_segments(duration, silences)
            await self.hass.async_add_executor_job(self.db.set_plan, rec_id, duration, plan)
            self._notify()

        start_idx = await self.hass.async_add_executor_job(self.db.done_segment_count, rec_id)
        failures_in_row = 0
        for idx in range(start_idx, len(plan)):
            if not self._allowed_now():
                return  # pick up here again when the window opens
            if idx > start_idx:
                # A newer recording arrived meanwhile: do that one first. This one
                # keeps its finished pieces and is resumed later.
                newest = await self.hass.async_add_executor_job(self.db.next_job)
                if newest is not None and newest["id"] != rec_id:
                    return
            seg_start, seg_end = plan[idx]
            try:
                pcm = await audio.decode_segment(ffmpeg, job["path"], seg_start, seg_end)
            except (audio.AudioError, OSError) as err:
                await self._audio_failed(rec_id, job["path"], err)
                return
            self._audio_failures = 0
            self._storage_down = False
            text = await self._transcribe(entity, metadata, pcm)
            if text is None and not await self._engine_alive(entity, metadata):
                # The engine went away: nothing is stored, the piece is done again later.
                if stand_in:
                    await asyncio.sleep(STT_DOWN_PAUSE)
                else:
                    self._mark_down()
                return
            if text is None:
                failures_in_row += 1
                if failures_in_row >= 5:
                    _LOGGER.warning(
                        "STT keeps failing; pausing %d s before retrying", STT_DOWN_PAUSE
                    )
                    await asyncio.sleep(STT_DOWN_PAUSE)
                    return  # resumes at this segment
                # Stored as failed, not as silence: it is tried again once the queue is empty.
            else:
                failures_in_row = 0
            progress = round((idx + 1) * 100 / len(plan), 1)
            await self.hass.async_add_executor_job(
                self.db.save_segment, rec_id, idx, seg_start, seg_end, text, progress
            )
            self._power.used(time.monotonic())
            self._notify()

        await self.hass.async_add_executor_job(
            self.db.finish, rec_id, engine_id, self.stt_entity_id
        )
        self._notify()
        # Event carries no names or transcript text: events are stored in the recorder.
        self.hass.bus.async_fire(
            EVENT_TRANSCRIBED,
            {
                "recording_id": rec_id,
                "kind": job["kind"],
                "started_at": job["started_at"],
                "segments": len(plan),
            },
        )

    async def _redo(self, job: dict[str, Any]) -> None:
        """Transcribe a finished recording again with the chosen engine.

        The old transcript stays in place and is replaced piece by piece, so the
        recording can be read and searched the whole time. A piece the engine
        fails on, or answers with nothing where there were words, keeps its old text.
        """
        rec_id: int = job["id"]
        entity = await self._primary()
        if entity is None:
            await self._pause_down()
            return
        metadata = self._metadata()
        if not entity.check_metadata(metadata):
            await asyncio.sleep(60)
            return
        ffmpeg = get_ffmpeg_manager(self.hass).binary
        plan = [tuple(p) for p in json.loads(job["plan"])]
        start_idx = int(job["redo"] or 0)
        for idx in range(start_idx, len(plan)):
            if not self._allowed_now():
                return
            if idx > start_idx:
                newest = await self.hass.async_add_executor_job(self.db.next_job)
                if newest is not None and newest["started_at"] > job["started_at"]:
                    return  # a newer recording arrived: resumed later at this piece
            seg_start, seg_end = plan[idx]
            try:
                pcm = await audio.decode_segment(ffmpeg, job["path"], seg_start, seg_end)
            except (audio.AudioError, OSError) as err:
                reason = await self.hass.async_add_executor_job(
                    storage_problem, job["path"], self.folders
                )
                if reason == "storage":
                    self._storage_down = True
                    await asyncio.sleep(STT_DOWN_PAUSE)
                    return
                # The file is gone or unreadable: keep the transcript there is.
                _LOGGER.warning("Could not read recording %d again: %s", rec_id, type(err).__name__)
                await self.hass.async_add_executor_job(self.db.set_redo, rec_id, None)
                return
            self._storage_down = False
            text = await self._transcribe(entity, metadata, pcm)
            if text is None and not await self._engine_alive(entity, metadata):
                self._mark_down()
                return
            if text is not None:
                await self.hass.async_add_executor_job(
                    self.db.redo_segment, rec_id, idx, seg_start, seg_end, text
                )
                self._power.used(time.monotonic())
            await self.hass.async_add_executor_job(self.db.set_redo, rec_id, idx + 1)
        await self.hass.async_add_executor_job(self.db.finish_redo, rec_id, self.stt_entity_id)
        self._notify()

    async def _retry_piece(self, piece: dict[str, Any]) -> None:
        """Transcribe one piece of a finished recording again."""
        entity = await self._primary()
        if entity is None:
            await self._pause_down()
            return
        metadata = self._metadata()
        ffmpeg = get_ffmpeg_manager(self.hass).binary
        rec_id, idx = piece["recording_id"], piece["idx"]
        try:
            pcm = await audio.decode_segment(
                ffmpeg, piece["path"], piece["start_s"], piece["end_s"]
            )
        except (audio.AudioError, OSError):
            reason = await self.hass.async_add_executor_job(
                storage_problem, piece["path"], self.folders
            )
            if reason == "storage":
                self._storage_down = True
                await asyncio.sleep(STT_DOWN_PAUSE)
                return
            pcm = None
        text = await self._transcribe(entity, metadata, pcm) if pcm is not None else None
        if pcm is not None and text is None and not await self._engine_alive(entity, metadata):
            self._mark_down()
            return  # the engine is off, the piece is not to blame
        await self.hass.async_add_executor_job(
            self.db.save_segment, rec_id, idx, piece["start_s"], piece["end_s"], text, None
        )
        self._notify()
        if text is None:
            _LOGGER.debug("Piece %d of recording %d failed again", idx, rec_id)
            await asyncio.sleep(RETRY_FAIL_PAUSE)

    async def _engine_alive(self, entity: Any, metadata: SpeechMetadata) -> bool:
        """Does the STT engine answer at all? Asked with one second of silence.

        An engine on another machine may be switched off. A piece that failed
        because nobody answered must wait, not be marked as not understood.
        """

        async def silence() -> AsyncIterator[bytes]:
            yield bytes(audio.BYTES_PER_SECOND)

        if self._last_probe_dead:
            self._last_probe_dead = False  # asked a moment ago, inside _transcribe
            return False
        try:
            async with asyncio.timeout(PROBE_TIMEOUT):
                result = await entity.internal_async_process_audio_stream(metadata, silence())
        except Exception:
            return False
        return result.result == SpeechResultState.SUCCESS

    async def _transcribe(self, entity: Any, metadata: SpeechMetadata, pcm: bytes) -> str | None:
        """Send one segment to the STT entity. None when every retry failed.

        Each try has a time limit: a machine that lost power does not close the
        connection, and without a limit the worker would wait on it for ever.
        """

        async def stream() -> AsyncIterator[bytes]:
            for pos in range(0, len(pcm), CHUNK_BYTES):
                yield pcm[pos : pos + CHUNK_BYTES]

        self._last_probe_dead = False
        for attempt in range(STT_RETRIES):
            try:
                async with asyncio.timeout(STT_TIMEOUT):
                    result = await entity.internal_async_process_audio_stream(metadata, stream())
            except Exception as err:  # STT engines raise many different errors
                _LOGGER.debug("STT attempt %d failed: %s", attempt + 1, type(err).__name__)
            else:
                if result.result == SpeechResultState.SUCCESS:
                    return result.text or ""
            # A machine that is switched off does not even refuse the connection,
            # so every further try would wait for its full time limit. Ask once
            # whether anybody is there before trying again.
            if not await self._engine_alive(entity, metadata):
                self._last_probe_dead = True
                return None
            await asyncio.sleep(5 * (attempt + 1))
        return None
