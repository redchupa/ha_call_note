"""Websocket commands for the search panel. Admin users only."""

from __future__ import annotations

from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, SIGNAL_UPDATED


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_stats)
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_search)
    websocket_api.async_register_command(hass, ws_transcript)
    websocket_api.async_register_command(hass, ws_refine_queue)
    websocket_api.async_register_command(hass, ws_set_refined)
    websocket_api.async_register_command(hass, ws_clear_refined)


def _date(value: Any) -> date:
    """'YYYY-MM-DD' -> date (raises vol.Invalid)."""
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise vol.Invalid("expected YYYY-MM-DD") from err


_KIND = vol.In(["call", "voice", "other"])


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
        vol.Optional("kind"): _KIND,
        vol.Optional("limit", default=200): vol.All(int, vol.Range(min=1, max=1000)),
        vol.Optional("offset", default=0): vol.All(int, vol.Range(min=0)),
        vol.Optional("date_from"): _date,
        vol.Optional("date_to"): _date,
        vol.Optional("name"): vol.All(str, vol.Length(max=100)),
    }
)
@websocket_api.async_response
async def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rows = await hass.async_add_executor_job(
        db.list_recordings,
        msg.get("kind"),
        msg["limit"],
        msg["offset"],
        msg.get("date_from"),
        msg.get("date_to"),
        msg.get("name"),
    )
    connection.send_result(msg["id"], {"recordings": rows})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/search",
        vol.Required("keyword"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Optional("limit", default=100): vol.All(int, vol.Range(min=1, max=500)),
        vol.Optional("kind"): _KIND,
        vol.Optional("date_from"): _date,
        vol.Optional("date_to"): _date,
    }
)
@websocket_api.async_response
async def ws_search(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    hits = await hass.async_add_executor_job(
        db.search,
        msg["keyword"],
        msg["limit"],
        msg.get("kind"),
        msg.get("date_from"),
        msg.get("date_to"),
    )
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


# ---- refine step -----------------------------------------------------------
# An outside helper (for example a Claude Code session on the owner's PC, see
# claude/SKILL.md) reads a transcript, writes a one-line title and corrected
# segment texts back. Raw STT text is kept untouched; search covers both.


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/refine_queue",
        vol.Optional("limit", default=20): vol.All(int, vol.Range(min=1, max=200)),
    }
)
@websocket_api.async_response
async def ws_refine_queue(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], await hass.async_add_executor_job(db.refine_queue, msg["limit"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_refined",
        vol.Required("recording_id"): int,
        vol.Required("title"): vol.All(str, vol.Length(max=300)),
        vol.Optional("fixes", default=[]): vol.All(
            [
                vol.Schema(
                    {
                        vol.Required("idx"): vol.All(int, vol.Range(min=0)),
                        vol.Optional("text", default=""): vol.All(str, vol.Length(max=4000)),
                        # True hides a line STT made up during silence
                        vol.Optional("drop", default=False): bool,
                    }
                )
            ],
            vol.Length(max=5000),
        ),
        vol.Optional("passes"): vol.All(int, vol.Range(min=0, max=10)),
    }
)
@websocket_api.async_response
async def ws_set_refined(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    fixes = [(f["idx"], None if f["drop"] else f["text"]) for f in msg["fixes"]]
    count = await hass.async_add_executor_job(
        db.set_refined, msg["recording_id"], msg["title"], fixes, msg.get("passes")
    )
    if count is None:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"corrected_segments": count})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/clear_refined", vol.Required("recording_id"): int}
)
@websocket_api.async_response
async def ws_clear_refined(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    if not await hass.async_add_executor_job(db.clear_refined, msg["recording_id"]):
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {})
