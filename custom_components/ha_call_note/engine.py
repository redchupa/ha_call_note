"""Background work: scan folders, then transcribe one segment at a time."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
import json
import logging
from typing import Any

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
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from . import audio
from .const import (
    AUDIO_EXTENSIONS,
    CONF_ACTIVE_END,
    CONF_ACTIVE_START,
    CONF_FOLDERS,
    CONF_LANGUAGE,
    CONF_SCAN_INTERVAL,
    CONF_STT_ENTITY,
    DEFAULT_ACTIVE_END,
    DEFAULT_ACTIVE_START,
    DEFAULT_LANGUAGE,
    DEFAULT_SCAN_INTERVAL,
    EVENT_TRANSCRIBED,
    SIGNAL_UPDATED,
)
from .db import NoteDB
from .filename_parser import parse_filename
from .scanner import delete_file, scan_folders, sizes

_LOGGER = logging.getLogger(__name__)

STABLE_WAIT = 20  # seconds between the two size checks of a new file
STT_RETRIES = 3
STT_DOWN_PAUSE = 300  # seconds to wait when the STT engine keeps failing
RETRY_FAIL_PAUSE = 120  # seconds to wait after a failed piece failed again
CHUNK_BYTES = 8192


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
        self.folders = parse_folders(conf[CONF_FOLDERS])
        self.language: str = conf.get(CONF_LANGUAGE, DEFAULT_LANGUAGE)
        self.scan_interval = int(conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)) * 60
        self.active_start = int(conf.get(CONF_ACTIVE_START, DEFAULT_ACTIVE_START))
        self.active_end = int(conf.get(CONF_ACTIVE_END, DEFAULT_ACTIVE_END))
        self._wake = asyncio.Event()
        self._scan_lock = asyncio.Lock()
        self._stt_warned = False
        self._stt_down = False  # the engine did not answer the last time it was asked

    # ---- lifecycle ----------------------------------------------------

    def start(self) -> None:
        self.entry.async_create_background_task(
            self.hass, self._scan_loop(), "ha_call_note scan"
        )
        self.entry.async_create_background_task(
            self.hass, self._worker_loop(), "ha_call_note worker"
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
            except Exception:
                _LOGGER.exception("Backup of the notes database failed")
            await asyncio.sleep(self.scan_interval)

    async def async_scan(self) -> int:
        """Register new, fully uploaded files. Returns how many were added."""
        async with self._scan_lock:
            found = await self.hass.async_add_executor_job(
                scan_folders, self.folders, AUDIO_EXTENSIONS
            )
            known = await self.hass.async_add_executor_job(self.db.known_paths)
            # A sync app may upload a file again that the owner deleted here.
            gone = await self.hass.async_add_executor_job(self.db.deleted_paths)
            for path in gone.intersection(found):
                await self.hass.async_add_executor_job(delete_file, path, self.folders)
            new = {p: f for p, f in found.items() if p not in known}
            if not new:
                return 0
            # A file still being uploaded keeps growing: check its size twice.
            await asyncio.sleep(STABLE_WAIT)
            now_sizes = await self.hass.async_add_executor_job(sizes, list(new))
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

    async def _worker_loop(self) -> None:
        while True:
            try:
                if not self._allowed_now():
                    await asyncio.sleep(300)
                    continue
                job = await self.hass.async_add_executor_job(self.db.next_job)
                redo = await self.hass.async_add_executor_job(self.db.next_redo)
                # Newest first, whether it was never transcribed or is being redone.
                if redo is not None and (job is None or redo["started_at"] > job["started_at"]):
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
        entity = async_get_speech_to_text_entity(self.hass, self.stt_entity_id)
        if entity is None:
            if not self._stt_warned:
                _LOGGER.warning("STT entity %s is not available yet", self.stt_entity_id)
                self._stt_warned = True
            await asyncio.sleep(60)
            return
        self._stt_warned = False
        metadata = self._metadata()
        if not entity.check_metadata(metadata):
            await self.hass.async_add_executor_job(
                self.db.fail,
                rec_id,
                f"{self.stt_entity_id} does not accept {self.language} 16 kHz PCM",
            )
            self._notify()
            return

        ffmpeg = get_ffmpeg_manager(self.hass).binary
        if job["plan"]:
            plan = [tuple(p) for p in json.loads(job["plan"])]
        else:
            try:
                duration, silences = await audio.analyze(ffmpeg, job["path"])
            except (audio.AudioError, OSError) as err:
                await self.hass.async_add_executor_job(self.db.fail, rec_id, str(err))
                self._notify()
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
                await self.hass.async_add_executor_job(self.db.fail, rec_id, str(err))
                self._notify()
                return
            text = await self._transcribe(entity, metadata, pcm)
            if text is None and not await self._engine_alive(entity, metadata):
                await self._wait_for_engine()
                return  # nothing stored: resumes at this segment
            self._stt_down = False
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
            self._notify()

        await self.hass.async_add_executor_job(self.db.finish, rec_id, self.stt_entity_id)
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
        """Transcribe a finished recording again with the current engine.

        The old transcript stays in place and is replaced piece by piece, so the
        recording can be read and searched the whole time. A piece the engine
        fails on keeps its old text.
        """
        rec_id: int = job["id"]
        entity = async_get_speech_to_text_entity(self.hass, self.stt_entity_id)
        metadata = self._metadata()
        if entity is None or not entity.check_metadata(metadata):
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
                # The file is gone or unreadable: keep the transcript there is.
                _LOGGER.warning("Could not read recording %d again: %s", rec_id, err)
                await self.hass.async_add_executor_job(self.db.set_redo, rec_id, None)
                return
            text = await self._transcribe(entity, metadata, pcm)
            if text is None and not await self._engine_alive(entity, metadata):
                await self._wait_for_engine()
                return
            self._stt_down = False
            if text is not None:
                await self.hass.async_add_executor_job(
                    self.db.save_segment, rec_id, idx, seg_start, seg_end, text, None
                )
            await self.hass.async_add_executor_job(self.db.set_redo, rec_id, idx + 1)
        await self.hass.async_add_executor_job(self.db.finish_redo, rec_id, self.stt_entity_id)
        self._notify()

    async def _retry_piece(self, piece: dict[str, Any]) -> None:
        """Transcribe one piece of a finished recording again."""
        entity = async_get_speech_to_text_entity(self.hass, self.stt_entity_id)
        if entity is None:
            await asyncio.sleep(60)
            return
        metadata = self._metadata()
        ffmpeg = get_ffmpeg_manager(self.hass).binary
        rec_id, idx = piece["recording_id"], piece["idx"]
        try:
            pcm = await audio.decode_segment(
                ffmpeg, piece["path"], piece["start_s"], piece["end_s"]
            )
        except (audio.AudioError, OSError):
            pcm = None
        text = await self._transcribe(entity, metadata, pcm) if pcm is not None else None
        if pcm is not None and text is None and not await self._engine_alive(entity, metadata):
            await self._wait_for_engine()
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

        try:
            result = await entity.internal_async_process_audio_stream(metadata, silence())
        except Exception:
            return False
        return result.result == SpeechResultState.SUCCESS

    async def _wait_for_engine(self) -> None:
        if not self._stt_down:
            self._stt_down = True
            _LOGGER.warning(
                "The STT engine %s does not answer; recordings wait until it is back",
                self.stt_entity_id,
            )
        await asyncio.sleep(STT_DOWN_PAUSE)

    async def _transcribe(self, entity: Any, metadata: SpeechMetadata, pcm: bytes) -> str | None:
        """Send one segment to the STT entity. None when every retry failed."""

        async def stream() -> AsyncIterator[bytes]:
            for pos in range(0, len(pcm), CHUNK_BYTES):
                yield pcm[pos : pos + CHUNK_BYTES]

        for attempt in range(STT_RETRIES):
            try:
                result = await entity.internal_async_process_audio_stream(metadata, stream())
            except Exception as err:  # STT engines raise many different errors
                _LOGGER.debug("STT attempt %d failed: %s", attempt + 1, err)
            else:
                if result.result == SpeechResultState.SUCCESS:
                    return result.text or ""
            await asyncio.sleep(5 * (attempt + 1))
        return None
