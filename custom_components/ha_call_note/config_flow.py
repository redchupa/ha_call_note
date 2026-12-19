"""Config and options flow for Call Note."""

from __future__ import annotations

import os
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_ACTIVE_END,
    CONF_ACTIVE_START,
    CONF_CALENDAR_ENTITY,
    CONF_DB_DIR,
    CONF_EMBED_MODEL,
    CONF_EMBED_URL,
    CONF_RERANK_URL,
    CONF_FALLBACK_STT,
    CONF_POWER_OFF_URL,
    CONF_WAKE_MAC,
    CONF_FOLDERS,
    CONF_LANGUAGE,
    CONF_NOTIFY,
    CONF_NOTIFY_MIN,
    CONF_PURGE_DAYS,
    CONF_PUSH_HOURS,
    CONF_SCAN_INTERVAL,
    CONF_STT_ENTITY,
    CONF_TODO_ENTITY,
    DEFAULT_ACTIVE_END,
    DEFAULT_ACTIVE_START,
    DEFAULT_EMBED_MODEL,
    DEFAULT_LANGUAGE,
    DEFAULT_NOTIFY_MIN,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_PURGE_DAYS,
)
from .engine import parse_folders
from .outbox import (
    DEFAULT_PUSH_HOURS,
    MAX_PUSH_HOURS,
    bad_notify_targets,
    notify_choices,
    notify_targets,
)
from .power import clean_mac
from .scanner import unsafe_folder

_HOUR = selector.NumberSelector(
    selector.NumberSelectorConfig(min=0, max=23, step=1, mode=selector.NumberSelectorMode.BOX)
)


def _schema(hass: HomeAssistant, current: dict[str, Any]) -> vol.Schema:
    chosen = notify_targets(current.get(CONF_NOTIFY))
    targets = notify_choices(
        [(s.entity_id, s.name) for s in hass.states.async_all("notify")],
        list(hass.services.async_services_for_domain("notify")),
        chosen,
    )
    return vol.Schema(
        {
            vol.Required(
                CONF_STT_ENTITY, default=current.get(CONF_STT_ENTITY, vol.UNDEFINED)
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="stt")),
            vol.Required(
                CONF_FOLDERS, default=current.get(CONF_FOLDERS, "/media/")
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            vol.Required(
                CONF_LANGUAGE, default=current.get(CONF_LANGUAGE, DEFAULT_LANGUAGE)
            ): str,
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=current.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=1440, step=1, unit_of_measurement="min",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_ACTIVE_START, default=current.get(CONF_ACTIVE_START, DEFAULT_ACTIVE_START)
            ): _HOUR,
            vol.Required(
                CONF_ACTIVE_END, default=current.get(CONF_ACTIVE_END, DEFAULT_ACTIVE_END)
            ): _HOUR,
            vol.Required(
                CONF_DB_DIR, default=current.get(CONF_DB_DIR, hass.config.path(DOMAIN))
            ): str,
            # Optional: used for recent recordings while the engine above is switched off.
            vol.Optional(
                CONF_FALLBACK_STT,
                description={"suggested_value": current.get(CONF_FALLBACK_STT)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="stt")),
            # Optional: things to do found by the refine step are added to this list.
            vol.Optional(
                CONF_TODO_ENTITY,
                description={"suggested_value": current.get(CONF_TODO_ENTITY)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="todo")),
            # Optional: dated appointments found by the refine step become calendar events.
            vol.Optional(
                CONF_CALENDAR_ENTITY,
                description={"suggested_value": current.get(CONF_CALENDAR_ENTITY)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="calendar")),
            # Optional: tell the owner about a new recording that matters.
            vol.Optional(
                CONF_NOTIFY, description={"suggested_value": chosen}
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[selector.SelectOptionDict(**t) for t in targets],
                    multiple=True,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_NOTIFY_MIN, default=current.get(CONF_NOTIFY_MIN, DEFAULT_NOTIFY_MIN)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(min=1, max=100, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            # To-dos, appointments and notices are only sent for a recording this recent.
            vol.Required(
                CONF_PUSH_HOURS, default=current.get(CONF_PUSH_HOURS, DEFAULT_PUSH_HOURS)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=MAX_PUSH_HOURS, step=1, unit_of_measurement="h",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            # 0 = never. Otherwise audio files are deleted this many days after
            # their recording was put away.
            vol.Required(
                CONF_PURGE_DAYS, default=current.get(CONF_PURGE_DAYS, 0)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=3650, step=1, unit_of_measurement="d",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            # Optional: an embedding server on the owner's network, for meaning search.
            vol.Optional(
                CONF_EMBED_URL, description={"suggested_value": current.get(CONF_EMBED_URL)}
            ): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL)),
            vol.Required(
                CONF_EMBED_MODEL, default=current.get(CONF_EMBED_MODEL, DEFAULT_EMBED_MODEL)
            ): str,
            # Optional: scores each candidate against the question, so that
            # unrelated recordings can be left out of the answer.
            vol.Optional(
                CONF_RERANK_URL, description={"suggested_value": current.get(CONF_RERANK_URL)}
            ): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL)),
            # Optional: switch the machine with the engine on when work waits for it
            # (Wake-on-LAN), and off again when the work is done.
            vol.Optional(
                CONF_WAKE_MAC, description={"suggested_value": current.get(CONF_WAKE_MAC)}
            ): str,
            vol.Optional(
                CONF_POWER_OFF_URL, description={"suggested_value": current.get(CONF_POWER_OFF_URL)}
            ): selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL)),
        }
    )


def _missing_folders(raw: str) -> list[str]:
    return [f for f in parse_folders(raw) if not os.path.isdir(f)]


def _unsafe_folders(raw: str, config_dir: str) -> list[str]:
    return [f for f in parse_folders(raw) if unsafe_folder(f, config_dir)]


async def _validate(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, str]:
    if not parse_folders(user_input[CONF_FOLDERS]):
        return {CONF_FOLDERS: "no_folders"}
    if await hass.async_add_executor_job(_missing_folders, user_input[CONF_FOLDERS]):
        return {CONF_FOLDERS: "folder_not_found"}
    if await hass.async_add_executor_job(_unsafe_folders, user_input[CONF_FOLDERS], hass.config.config_dir):
        return {CONF_FOLDERS: "folder_not_allowed"}
    for key in (CONF_EMBED_URL, CONF_RERANK_URL, CONF_POWER_OFF_URL):
        url = (user_input.get(key) or "").strip()
        if url and not url.startswith(("http://", "https://")):
            return {key: "bad_url"}
    mac = str(user_input.get(CONF_WAKE_MAC) or "").strip()
    if mac and not clean_mac(mac):
        return {CONF_WAKE_MAC: "bad_mac"}
    if (user_input.get(CONF_POWER_OFF_URL) or "").strip() and not mac:
        return {CONF_POWER_OFF_URL: "off_needs_wake"}
    if bad_notify_targets(user_input.get(CONF_NOTIFY)):
        return {CONF_NOTIFY: "bad_notify"}
    if 0 < int(user_input.get(CONF_PURGE_DAYS) or 0) < MIN_PURGE_DAYS:
        return {CONF_PURGE_DAYS: "purge_too_soon"}
    return {}


def _normalize(user_input: dict[str, Any]) -> dict[str, Any]:
    data = dict(user_input)
    for key in (
        CONF_SCAN_INTERVAL, CONF_ACTIVE_START, CONF_ACTIVE_END, CONF_NOTIFY_MIN, CONF_PURGE_DAYS, CONF_PUSH_HOURS,
    ):
        data[key] = int(data[key])
    # A field that was emptied is stored as empty: left out, the value from the
    # first setup would come back and the owner could never switch it off.
    for key in (
        CONF_EMBED_URL, CONF_RERANK_URL, CONF_FALLBACK_STT, CONF_TODO_ENTITY, CONF_CALENDAR_ENTITY,
        CONF_POWER_OFF_URL,
    ):
        data[key] = str(data.get(key) or "").strip()
    data[CONF_WAKE_MAC] = clean_mac(data.get(CONF_WAKE_MAC))
    if CONF_EMBED_MODEL in data:
        data[CONF_EMBED_MODEL] = str(data[CONF_EMBED_MODEL]).strip()
    data[CONF_NOTIFY] = notify_targets(data.get(CONF_NOTIFY))
    return data


class CallNoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Call Note from the UI."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _validate(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title="Call Note", data=_normalize(user_input))
        return self.async_show_form(
            step_id="user", data_schema=_schema(self.hass, user_input or {}), errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return CallNoteOptionsFlow()


class CallNoteOptionsFlow(OptionsFlow):
    """Change folders, STT entity and working hours later."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _validate(self.hass, user_input)
            if not errors:
                return self.async_create_entry(data=_normalize(user_input))
        current = {**self.config_entry.data, **self.config_entry.options, **(user_input or {})}
        return self.async_show_form(
            step_id="init", data_schema=_schema(self.hass, current), errors=errors
        )
