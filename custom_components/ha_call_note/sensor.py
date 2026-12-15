"""Sensors: queue size, progress, last transcribed recording.

Sensor states and attributes never carry contact names or transcript text,
because the recorder keeps them and they end up in backups.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import CallNoteConfigEntry
from .const import (
    DEVICE_MANUFACTURER,
    DEVICE_MODEL,
    DEVICE_SW_VERSION,
    DOMAIN,
    SIGNAL_UPDATED,
)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallNoteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(
        [
            QueueSensor(entry),
            DoneSensor(entry),
            ProgressSensor(entry),
            LastRecordingSensor(entry),
        ],
        update_before_add=True,
    )


# entry id -> the count that is being made right now, shared by the sensors
_STATS_JOBS: dict[str, Any] = {}


class CallNoteSensor(SensorEntity):
    """Base: refresh from the database whenever the engine signals a change."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: CallNoteConfigEntry, key: str) -> None:
        self._entry = entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Call Note",
            manufacturer=DEVICE_MANUFACTURER,
            model=DEVICE_MODEL,
            sw_version=DEVICE_SW_VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._stats: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATED, self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        self.async_schedule_update_ha_state(True)

    async def async_update(self) -> None:
        # The sensors are refreshed together: one count serves all of them.
        job = _STATS_JOBS.get(self._entry.entry_id)
        if job is None or job.done():
            job = self.hass.async_add_executor_job(self._entry.runtime_data.db.stats)
            _STATS_JOBS[self._entry.entry_id] = job
        self._stats = await job


class QueueSensor(CallNoteSensor):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:tray-full"

    def __init__(self, entry: CallNoteConfigEntry) -> None:
        super().__init__(entry, "queue")

    @property
    def native_value(self) -> int:
        return self._stats.get("pending", 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "errors": self._stats.get("error", 0),
            "failed_pieces": self._stats.get("failed_segments", 0),
        }


class DoneSensor(CallNoteSensor):
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:text-box-check-outline"

    def __init__(self, entry: CallNoteConfigEntry) -> None:
        super().__init__(entry, "done")

    @property
    def native_value(self) -> int:
        return self._stats.get("done", 0)


class ProgressSensor(CallNoteSensor):
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:progress-clock"

    def __init__(self, entry: CallNoteConfigEntry) -> None:
        super().__init__(entry, "progress")

    @property
    def native_value(self) -> float | None:
        current = self._stats.get("current")
        return current["progress"] if current else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self._stats.get("current")
        if not current:
            return {}
        return {
            "recording_id": current["id"],
            "kind": current["kind"],
            "duration": current["duration"],
        }


class LastRecordingSensor(CallNoteSensor):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry: CallNoteConfigEntry) -> None:
        super().__init__(entry, "last_recording")

    @property
    def native_value(self) -> datetime | None:
        last = self._stats.get("last")
        if not last:
            return None
        started = datetime.fromisoformat(last["started_at"])
        return started.replace(tzinfo=dt_util.get_default_time_zone())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self._stats.get("last")
        if not last:
            return {}
        return {
            "recording_id": last["id"],
            "kind": last["kind"],
            "duration": last["duration"],
        }
