"""Call Note: transcribe phone call / voice recordings with a local STT entity."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging
import os
import tempfile
from typing import Any

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from . import websocket
from .audio_view import CallNoteAudioView, CallNoteDownloadView
from .const import (
    ATTR_RECORDING_ID,
    CONF_DB_DIR,
    LIVE_OPTIONS,
    DOMAIN,
    SERVICE_RESCAN,
    SERVICE_RETRANSCRIBE,
    SERVICE_RETRY_ERRORS,
    SIGNAL_UPDATED,
)
from .db import NoteDB
from .downloads import Mp3Maker
from .engine import CallNoteEngine
from .panel import async_remove_panel, async_setup_panel

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class CallNoteData:
    db: NoteDB
    engine: CallNoteEngine
    mp3: Mp3Maker
    # The options the engine was started with. Options that are read each time
    # they are used (where to-dos, appointments and notices go) are left out,
    # so changing those does not restart the engine.
    started_with: dict[str, Any]


def _engine_options(entry: ConfigEntry) -> dict[str, Any]:
    conf = {**entry.data, **entry.options}
    return {key: value for key, value in conf.items() if key not in LIVE_OPTIONS}


type CallNoteConfigEntry = ConfigEntry[CallNoteData]


def _loaded_data(hass: HomeAssistant) -> CallNoteData:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions and websocket commands once."""

    async def rescan(call: ServiceCall) -> dict[str, int]:
        added = await _loaded_data(hass).engine.async_scan()
        return {"added": added}

    async def retranscribe(call: ServiceCall) -> None:
        data = _loaded_data(hass)
        ok = await hass.async_add_executor_job(data.db.reset, call.data[ATTR_RECORDING_ID])
        if not ok:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unknown_recording"
            )
        async_dispatcher_send(hass, SIGNAL_UPDATED)
        data.engine.wake()

    async def retry_errors(call: ServiceCall) -> dict[str, int]:
        data = _loaded_data(hass)
        count = await hass.async_add_executor_job(data.db.retry_errors)
        async_dispatcher_send(hass, SIGNAL_UPDATED)
        data.engine.wake()
        return {"queued": count}

    hass.services.async_register(
        DOMAIN, SERVICE_RESCAN, rescan, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RETRANSCRIBE,
        retranscribe,
        schema=vol.Schema({vol.Required(ATTR_RECORDING_ID): cv.positive_int}),
    )
    hass.services.async_register(
        DOMAIN, SERVICE_RETRY_ERRORS, retry_errors, supports_response=SupportsResponse.OPTIONAL
    )
    websocket.async_register(hass)
    hass.http.register_view(CallNoteAudioView())
    hass.http.register_view(CallNoteDownloadView())
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CallNoteConfigEntry) -> bool:
    db_dir = entry.options.get(CONF_DB_DIR) or entry.data.get(CONF_DB_DIR) or hass.config.path(DOMAIN)
    db = await hass.async_add_executor_job(NoteDB, os.path.join(db_dir, "notes.db"))
    if db.restored_from is not None:
        _LOGGER.error(
            "The notes database was damaged and set aside; %s",
            f"restored from backup {db.restored_from}" if db.restored_from else "no good backup was found",
        )
        persistent_notification.async_create(
            hass,
            (
                f"통화 노트 DB가 손상되어 백업({db.restored_from})으로 되돌렸습니다. 그 뒤에 받아쓴 녹음은 다시 받아씁니다."
                if db.restored_from
                else "통화 노트 DB가 손상되었고 쓸 수 있는 백업이 없어 새로 시작했습니다. 녹음 파일은 그대로이며 다시 받아씁니다."
            )
            + " 손상된 파일은 같은 폴더에 notes.db.broken-… 이름으로 남겨 두었습니다.",
            title="통화 노트",
            notification_id=f"{DOMAIN}_db_restored",
        )
    engine = CallNoteEngine(hass, entry, db)
    mp3 = Mp3Maker(os.path.join(tempfile.gettempdir(), f"{DOMAIN}_mp3"))
    await hass.async_add_executor_job(mp3.clear)  # left over from a crash
    entry.runtime_data = CallNoteData(db=db, engine=engine, mp3=mp3, started_with=_engine_options(entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    async def purge_mp3(_now: Any) -> None:
        await hass.async_add_executor_job(mp3.purge)

    entry.async_on_unload(async_track_time_interval(hass, purge_mp3, timedelta(minutes=15)))
    engine.start()
    await async_setup_panel(hass)
    return True


async def _async_reload(hass: HomeAssistant, entry: CallNoteConfigEntry) -> None:
    if _engine_options(entry) == entry.runtime_data.started_with:
        return  # only where results are sent changed: nothing to restart
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CallNoteConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        # Background tasks created with entry.async_create_background_task are
        # cancelled by the entry itself on unload.
        await hass.async_add_executor_job(entry.runtime_data.db.close)
        await hass.async_add_executor_job(entry.runtime_data.mp3.clear)
        async_remove_panel(hass)  # single_config_entry: nothing left to show
    return unloaded
