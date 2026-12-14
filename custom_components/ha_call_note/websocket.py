"""Websocket commands for the search panel. Admin users only."""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import CONF_TODO_ENTITY, DOMAIN, SIGNAL_UPDATED

_LOGGER = logging.getLogger(__name__)


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_stats)
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_search)
    websocket_api.async_register_command(hass, ws_transcript)
    websocket_api.async_register_command(hass, ws_refine_queue)
    websocket_api.async_register_command(hass, ws_set_refined)
    websocket_api.async_register_command(hass, ws_clear_refined)
    websocket_api.async_register_command(hass, ws_people)
    websocket_api.async_register_command(hass, ws_edit_segment)
    websocket_api.async_register_command(hass, ws_replace_in_recording)
    websocket_api.async_register_command(hass, ws_glossary_suggestions)
    websocket_api.async_register_command(hass, ws_set_mark)
    websocket_api.async_register_command(hass, ws_glossary_list)
    websocket_api.async_register_command(hass, ws_glossary_set)
    websocket_api.async_register_command(hass, ws_glossary_delete)


def _date(value: Any) -> date:
    """'YYYY-MM-DD' -> date (raises vol.Invalid)."""
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise vol.Invalid("expected YYYY-MM-DD") from err


_KIND = vol.In(["call", "voice", "other"])
_WHO = vol.All(str, vol.Length(min=1, max=200))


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
        vol.Optional("who"): _WHO,
        vol.Optional("starred", default=False): bool,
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
        msg.get("who"),
        msg["starred"],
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
        vol.Optional("who"): _WHO,
        vol.Optional("starred", default=False): bool,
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
        msg.get("who"),
        msg["starred"],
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
        vol.Optional("summary"): vol.All(str, vol.Length(max=2000)),
        vol.Optional("todos"): vol.All([vol.All(str, vol.Length(max=500))], vol.Length(max=30)),
    }
)
@websocket_api.async_response
async def ws_set_refined(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    fixes = [(f["idx"], None if f["drop"] else f["text"]) for f in msg["fixes"]]
    before = await hass.async_add_executor_job(db.get_recording, msg["recording_id"])
    count = await hass.async_add_executor_job(
        db.set_refined,
        msg["recording_id"],
        msg["title"],
        fixes,
        msg.get("passes"),
        msg.get("summary"),
        msg.get("todos"),
    )
    if count is None or before is None:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    added = 0
    if not before["todos"]:  # only the first time, so refining again adds no duplicates
        after = await hass.async_add_executor_job(db.get_recording, msg["recording_id"])
        added = await _add_todos(hass, after["todos"] if after else [])
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"corrected_segments": count, "todos_added": added})


async def _add_todos(hass: HomeAssistant, todos: list[str]) -> int:
    """Put things to do on the to-do list chosen in the options, when one is chosen."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    entity_id = {**entries[0].data, **entries[0].options}.get(CONF_TODO_ENTITY) if entries else None
    if not entity_id or not todos:
        return 0
    added = 0
    for item in todos:
        try:
            await hass.services.async_call(
                "todo", "add_item", {"entity_id": entity_id, "item": item}, blocking=True
            )
            added += 1
        except Exception as err:  # a broken to-do list must not lose the refine result
            _LOGGER.warning("Could not add an item to %s: %s", entity_id, type(err).__name__)
            break
    return added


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


# ---- people, stars and memos ------------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/people"})
@websocket_api.async_response
async def ws_people(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], {"people": await hass.async_add_executor_job(db.people)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_mark",
        vol.Required("recording_id"): int,
        vol.Optional("starred"): bool,
        vol.Optional("note"): vol.All(str, vol.Length(max=4000)),
    }
)
@websocket_api.async_response
async def ws_set_mark(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    ok = await hass.async_add_executor_job(
        db.set_mark, msg["recording_id"], msg.get("starred"), msg.get("note")
    )
    if not ok:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    connection.send_result(msg["id"], {})


# ---- word list: words the STT engine keeps getting wrong ---------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/glossary_list"})
@websocket_api.async_response
async def ws_glossary_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], {"entries": await hass.async_add_executor_job(db.glossary_list)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/glossary_set",
        vol.Required("wrong"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Required("right"): vol.All(str, vol.Length(min=1, max=100)),
    }
)
@websocket_api.async_response
async def ws_glossary_set(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    changed = await hass.async_add_executor_job(db.glossary_set, msg["wrong"], msg["right"])
    if changed is None:
        connection.send_error(msg["id"], "invalid", "The wrong word needs two letters or more and must differ from the right one")
        return
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"changed_lines": changed})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/glossary_delete", vol.Required("wrong"): str}
)
@websocket_api.async_response
async def ws_glossary_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    changed = await hass.async_add_executor_job(db.glossary_delete, msg["wrong"])
    if changed is None:
        connection.send_error(msg["id"], "not_found", "No such entry")
        return
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"changed_lines": changed})


# ---- the owner's own corrections ---------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/edit_segment",
        vol.Required("recording_id"): int,
        vol.Required("idx"): vol.All(int, vol.Range(min=0)),
        # Leave out (or send the raw text) to withdraw the edit.
        vol.Optional("text"): vol.All(str, vol.Length(max=8000)),
    }
)
@websocket_api.async_response
async def ws_edit_segment(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    line = await hass.async_add_executor_job(
        db.edit_segment, msg["recording_id"], msg["idx"], msg.get("text")
    )
    if line is None:
        connection.send_error(msg["id"], "not_found", "Unknown line")
        return
    connection.send_result(msg["id"], line)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/replace_in_recording",
        vol.Required("recording_id"): int,
        vol.Required("find"): vol.All(str, vol.Length(min=1, max=100)),
        vol.Required("replace"): vol.All(str, vol.Length(max=100)),
    }
)
@websocket_api.async_response
async def ws_replace_in_recording(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    changed = await hass.async_add_executor_job(
        db.replace_in_recording, msg["recording_id"], msg["find"], msg["replace"]
    )
    connection.send_result(msg["id"], {"changed_lines": changed})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/glossary_suggestions"})
@websocket_api.async_response
async def ws_glossary_suggestions(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(
        msg["id"], {"suggestions": await hass.async_add_executor_job(db.glossary_suggestions)}
    )
