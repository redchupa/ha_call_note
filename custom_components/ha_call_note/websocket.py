"""Websocket commands for the search panel. Admin users only."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_stats)
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_search)
    websocket_api.async_register_command(hass, ws_transcript)


def _db(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg_id: int):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg_id, "not_loaded", "Call Note is not set up")
        return None
    return entries[0].runtime_data.db


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/stats"})
@websocket_api.async_response
async def ws_stats(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], await hass.async_add_executor_job(db.stats))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/list",
        vol.Optional("kind"): vol.In(["call", "voice", "other"]),
        vol.Optional("limit", default=200): vol.All(int, vol.Range(min=1, max=1000)),
        vol.Optional("offset", default=0): vol.All(int, vol.Range(min=0)),
    }
)
@websocket_api.async_response
async def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rows = await hass.async_add_executor_job(
        db.list_recordings, msg.get("kind"), msg["limit"], msg["offset"]
    )
    connection.send_result(msg["id"], {"recordings": rows})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/search",
        vol.Required("keyword"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Optional("limit", default=100): vol.All(int, vol.Range(min=1, max=500)),
    }
)
@websocket_api.async_response
async def ws_search(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    hits = await hass.async_add_executor_job(db.search, msg["keyword"], msg["limit"])
    connection.send_result(msg["id"], {"hits": hits})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/transcript", vol.Required("recording_id"): int}
)
@websocket_api.async_response
async def ws_transcript(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rec = await hass.async_add_executor_job(db.get_recording, msg["recording_id"])
    if rec is None:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    rec.pop("path", None)  # the panel streams audio by id, never by file path
    segments = await hass.async_add_executor_job(db.transcript, msg["recording_id"])
    connection.send_result(msg["id"], {"recording": rec, "segments": segments})
