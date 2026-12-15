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
    CONF_DB_DIR,
    CONF_FALLBACK_STT,
    CONF_FOLDERS,
    CONF_LANGUAGE,
    CONF_SCAN_INTERVAL,
    CONF_STT_ENTITY,
    CONF_TODO_ENTITY,
    DEFAULT_ACTIVE_END,
    DEFAULT_ACTIVE_START,
    DEFAULT_LANGUAGE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .engine import parse_folders
from .scanner import unsafe_folder

_HOUR = selector.NumberSelector(
    selector.NumberSelectorConfig(min=0, max=23, step=1, mode=selector.NumberSelectorMode.BOX)
)


def _schema(hass: HomeAssistant, current: dict[str, Any]) -> vol.Schema:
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
    return {}


def _normalize(user_input: dict[str, Any]) -> dict[str, Any]:
    data = dict(user_input)
    for key in (CONF_SCAN_INTERVAL, CONF_ACTIVE_START, CONF_ACTIVE_END):
        data[key] = int(data[key])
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
