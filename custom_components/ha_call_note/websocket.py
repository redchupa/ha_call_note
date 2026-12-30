"""Websocket commands for the search panel. Admin users only."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .audio import AudioError
from .audio_view import DOWNLOAD_URL, mp3_file, recording_file
from .const import (
    CONF_CALENDAR_ENTITY,
    CONF_FOLDERS,
    CONF_NOTIFY,
    CONF_NOTIFY_MIN,
    CONF_PUSH_HOURS,
    CONF_TODO_ENTITY,
    DEFAULT_NOTIFY_MIN,
    DOMAIN,
    SIGNAL_UPDATED,
)
from .db import CATEGORIES, CATEGORY_FILTERS, DIRECTIONS, IMPORTANCE_PARTS, MAX_DIGEST, SUBCATEGORIES, taxonomy
from .downloads import download_name
from .outbox import (
    MAX_NOTIFY_TARGETS,
    MAX_PUSH_HOURS,
    bad_notify_targets,
    notify_choices,
    notify_targets,
    push_hours,
)
from .scanner import delete_file

_LOGGER = logging.getLogger(__name__)

DOWNLOAD_LINK_LIFE = timedelta(minutes=10)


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
    websocket_api.async_register_command(hass, ws_download_link)
    websocket_api.async_register_command(hass, ws_delete_audio)
    websocket_api.async_register_command(hass, ws_set_importance)
    websocket_api.async_register_command(hass, ws_delete_archived_audio)
    websocket_api.async_register_command(hass, ws_retranscribe)
    websocket_api.async_register_command(hass, ws_categories)
    websocket_api.async_register_command(hass, ws_taxonomy)
    websocket_api.async_register_command(hass, ws_classify_queue)
    websocket_api.async_register_command(hass, ws_glossary_list)
    websocket_api.async_register_command(hass, ws_glossary_set)
    websocket_api.async_register_command(hass, ws_glossary_delete)
    websocket_api.async_register_command(hass, ws_person)
    websocket_api.async_register_command(hass, ws_set_rule)
    websocket_api.async_register_command(hass, ws_rules)
    websocket_api.async_register_command(hass, ws_people_queue)
    websocket_api.async_register_command(hass, ws_set_person_digest)
    websocket_api.async_register_command(hass, ws_semantic_search)
    websocket_api.async_register_command(hass, ws_settings)
    websocket_api.async_register_command(hass, ws_set_settings)


def _date(value: Any) -> date:
    """'YYYY-MM-DD' -> date (raises vol.Invalid)."""
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise vol.Invalid("expected YYYY-MM-DD") from err


_KIND = vol.In(["call", "voice", "other"])
_WHO = vol.All(str, vol.Length(min=1, max=200))
_IMPORTANCE = vol.All(int, vol.Range(min=1, max=100))
_PARTS = vol.Schema({vol.Optional(k): vol.All(int, vol.Range(min=0, max=top)) for k, top in IMPORTANCE_PARTS.items()})


def _db(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg_id: int):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg_id, "not_loaded", "Call Note is not set up")
        return None
    return entries[0].runtime_data.db


def _mp3(hass: HomeAssistant):
    return hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.mp3


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/stats"})
@websocket_api.async_response
async def ws_stats(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    stats = await hass.async_add_executor_job(db.stats)
    stats["engine"] = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.engine.status()
    connection.send_result(msg["id"], stats)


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
        vol.Optional("archived", default=False): bool,
        vol.Optional("min_importance"): _IMPORTANCE,
        vol.Optional("category"): vol.In(CATEGORY_FILTERS),
        vol.Optional("direction"): vol.In(DIRECTIONS),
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
        msg["archived"],
        msg.get("min_importance"),
        msg.get("category"),
        msg.get("direction"),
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
        vol.Optional("archived", default=False): bool,
        vol.Optional("min_importance"): _IMPORTANCE,
        vol.Optional("category"): vol.In(CATEGORY_FILTERS),
        vol.Optional("direction"): vol.In(DIRECTIONS),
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
        msg["archived"],
        msg.get("min_importance"),
        msg.get("category"),
        msg.get("direction"),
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
        vol.Optional("unscored", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_refine_queue(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], await hass.async_add_executor_job(db.refine_queue, msg["limit"], msg["unscored"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_importance",
        vol.Required("recording_id"): int,
        vol.Optional("importance"): _IMPORTANCE,
        vol.Optional("category"): vol.In(CATEGORIES),
        vol.Optional("importance_parts"): _PARTS,
        vol.Optional("subcategory"): vol.In(SUBCATEGORIES),
        vol.Optional("direction"): vol.In(DIRECTIONS),
    }
)
@websocket_api.async_response
async def ws_set_importance(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """How much a recording is worth keeping, decided by the refine step."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    ok = await hass.async_add_executor_job(
        db.set_importance, msg["recording_id"], msg.get("importance"), msg.get("category"),
        msg.get("importance_parts"), msg.get("subcategory"), msg.get("direction"),
    )
    if not ok:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {})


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
        vol.Optional("importance"): _IMPORTANCE,
        vol.Optional("category"): vol.In(CATEGORIES),
        vol.Optional("subcategory"): vol.In(SUBCATEGORIES),
        vol.Optional("direction"): vol.In(DIRECTIONS),
        vol.Optional("importance_parts"): _PARTS,
        # Dated appointments: {"title", "start": date or date-time, "end" (optional)}
        vol.Optional("events"): vol.All(
            [
                vol.Schema(
                    {
                        vol.Required("title"): vol.All(str, vol.Length(max=300)),
                        vol.Required("start"): vol.All(str, vol.Length(max=40)),
                        vol.Optional("end"): vol.All(str, vol.Length(max=40)),
                    }
                )
            ],
            vol.Length(max=20),
        ),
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
        msg.get("importance"),
        msg.get("category"),
        msg.get("importance_parts"),
        msg.get("events"),
        msg.get("subcategory"),
        msg.get("direction"),
    )
    if count is None or before is None:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    added = await _add_todos(hass, db, msg["recording_id"])
    events = await _add_events(hass, db, msg["recording_id"])
    notified = await _announce(hass, db, msg["recording_id"])
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(
        msg["id"],
        {"corrected_segments": count, "todos_added": added, "events_added": events, "notified": notified},
    )


def _conf(hass: HomeAssistant) -> dict[str, Any]:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return {**entries[0].data, **entries[0].options} if entries else {}


async def _add_events(hass: HomeAssistant, db: Any, rec_id: int) -> int:
    """Put dated appointments in the calendar chosen in the options, when one is chosen."""
    conf = _conf(hass)
    entity_id = conf.get(CONF_CALENDAR_ENTITY)
    if not entity_id:
        return 0
    events = await hass.async_add_executor_job(
        db.claim_events, rec_id, push_hours(conf.get(CONF_PUSH_HOURS))
    )
    if not events:
        return 0
    rec = await hass.async_add_executor_job(db.get_recording, rec_id)
    note = f"통화 노트 · {(rec or {}).get('who') or '녹음'} · {str((rec or {}).get('started_at') or '')[:10]}"
    added = 0
    for at, event in enumerate(events):
        data: dict[str, Any] = {"entity_id": entity_id, "summary": event["title"], "description": note}
        start, end = event["start"], event.get("end")
        try:
            if len(start) <= 10:
                last = date.fromisoformat(end[:10]) if end else date.fromisoformat(start)
                data["start_date"] = start
                data["end_date"] = (max(last, date.fromisoformat(start)) + timedelta(days=1)).isoformat()
            else:
                begin = datetime.fromisoformat(start)
                finish = datetime.fromisoformat(end) if end and len(end) > 10 else begin + timedelta(hours=1)
                if finish <= begin:
                    finish = begin + timedelta(hours=1)
                data["start_date_time"] = begin.isoformat(sep=" ", timespec="seconds")
                data["end_date_time"] = finish.isoformat(sep=" ", timespec="seconds")
            await hass.services.async_call("calendar", "create_event", data, blocking=True)
            added += 1
        except Exception as err:  # a broken calendar must not lose the refine result
            _LOGGER.warning("Could not add an event to %s: %s", entity_id, type(err).__name__)
            # This one and the rest were not delivered: they go out with the next push.
            await hass.async_add_executor_job(db.unclaim_events, rec_id, events[at:])
            break
    return added


async def _announce(hass: HomeAssistant, db: Any, rec_id: int) -> bool:
    """Tell the owner about a recent recording that matters, when they asked for that."""
    conf = _conf(hass)
    targets = [t for t in notify_targets(conf.get(CONF_NOTIFY)) if t.startswith("notify.")]
    if not targets:
        return False
    least = int(conf.get(CONF_NOTIFY_MIN) or DEFAULT_NOTIFY_MIN)
    rec = await hass.async_add_executor_job(
        db.claim_notice, rec_id, least, push_hours(conf.get(CONF_PUSH_HOURS))
    )
    if rec is None:
        return False
    lines = [rec["title"], *[f"· {item}" for item in rec["todos"][:5]]]
    payload = {"title": f"중요 통화 ({rec['importance']}점) · {rec.get('who') or '녹음'}", "message": "\n".join(lines)}
    sent = False
    for target in targets:
        try:
            await _send_notice(hass, target, payload)
            sent = True
        except Exception as err:  # one phone that is away must not stop the others
            _LOGGER.warning("Could not send the notification to %s: %s", target, type(err).__name__)
    if not sent:  # nobody was told: the next push tries again
        await hass.async_add_executor_job(db.unclaim_notice, rec_id)
    return sent


async def _send_notice(hass: HomeAssistant, target: str, payload: dict[str, str]) -> None:
    """A notify entity gets notify.send_message; anything else is a notify action."""
    name = target.split(".", 1)[1]
    if hass.states.get(target) is None and hass.services.has_service("notify", name):
        await hass.services.async_call("notify", name, payload, blocking=True)
    else:
        await hass.services.async_call(
            "notify", "send_message", {"entity_id": target, **payload}, blocking=True
        )


# ---- settings the owner may change from the panel ----------------------------


def _choices(hass: HomeAssistant, domain: str) -> list[dict[str, str]]:
    found = [
        {"value": state.entity_id, "label": state.name or state.entity_id}
        for state in hass.states.async_all(domain)
    ]
    return sorted(found, key=lambda item: item["label"].lower())


def _settings(hass: HomeAssistant) -> dict[str, Any]:
    conf = _conf(hass)
    chosen = notify_targets(conf.get(CONF_NOTIFY))
    return {
        "todo_entity": conf.get(CONF_TODO_ENTITY) or "",
        "calendar_entity": conf.get(CONF_CALENDAR_ENTITY) or "",
        "notify_targets": chosen,
        "notify_min_importance": int(conf.get(CONF_NOTIFY_MIN) or DEFAULT_NOTIFY_MIN),
        "push_hours": push_hours(conf.get(CONF_PUSH_HOURS)),
        "choices": {
            "todo": _choices(hass, "todo"),
            "calendar": _choices(hass, "calendar"),
            "notify": notify_choices(
                [(s.entity_id, s.name) for s in hass.states.async_all("notify")],
                list(hass.services.async_services_for_domain("notify")),
                chosen,
            ),
        },
    }


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/settings"})
@callback
def ws_settings(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if not hass.config_entries.async_loaded_entries(DOMAIN):
        connection.send_error(msg["id"], "not_loaded", "Call Note is not set up")
        return
    connection.send_result(msg["id"], _settings(hass))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_settings",
        vol.Optional("todo_entity"): vol.All(str, vol.Length(max=255)),  # '' = none
        vol.Optional("calendar_entity"): vol.All(str, vol.Length(max=255)),
        vol.Optional("notify_targets"): vol.All(
            [vol.All(str, vol.Length(max=255))], vol.Length(max=MAX_NOTIFY_TARGETS)
        ),
        vol.Optional("notify_min_importance"): vol.All(int, vol.Range(min=1, max=100)),
        vol.Optional("push_hours"): vol.All(int, vol.Range(min=1, max=MAX_PUSH_HOURS)),
    }
)
@callback
def ws_set_settings(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_loaded", "Call Note is not set up")
        return
    entry = entries[0]
    options = dict(entry.options)
    for key, conf_key, domain in (
        ("todo_entity", CONF_TODO_ENTITY, "todo"),
        ("calendar_entity", CONF_CALENDAR_ENTITY, "calendar"),
    ):
        if key not in msg:
            continue
        value = msg[key].strip()
        # What is already stored may stay even when that entity is away right now.
        known = value == (options.get(conf_key) or entry.data.get(conf_key))
        if value and not known and (not value.startswith(f"{domain}.") or hass.states.get(value) is None):
            connection.send_error(msg["id"], "invalid_format", f"Unknown {domain} entity")
            return
        options[conf_key] = value
    if "notify_targets" in msg:
        if bad_notify_targets(msg["notify_targets"]):
            connection.send_error(msg["id"], "invalid_format", "A notify target starts with notify.")
            return
        options[CONF_NOTIFY] = notify_targets(msg["notify_targets"])
    if "notify_min_importance" in msg:
        options[CONF_NOTIFY_MIN] = msg["notify_min_importance"]
    if "push_hours" in msg:
        options[CONF_PUSH_HOURS] = msg["push_hours"]
    hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"], _settings(hass))


async def _add_todos(hass: HomeAssistant, db: Any, rec_id: int) -> int:
    """Put things to do on the to-do list chosen in the options, when one is chosen.
    Each one only once, and only for a recent recording, so working through years
    of old calls does not fill the list."""
    conf = _conf(hass)
    entity_id = conf.get(CONF_TODO_ENTITY)
    if not entity_id:
        return 0
    todos = await hass.async_add_executor_job(
        db.claim_todos, rec_id, push_hours(conf.get(CONF_PUSH_HOURS))
    )
    added = 0
    for at, item in enumerate(todos):
        try:
            await hass.services.async_call(
                "todo", "add_item", {"entity_id": entity_id, "item": item}, blocking=True
            )
            added += 1
        except Exception as err:  # a broken to-do list must not lose the refine result
            _LOGGER.warning("Could not add an item to %s: %s", entity_id, type(err).__name__)
            # This one and the rest were not delivered: they go out with the next push.
            await hass.async_add_executor_job(db.unclaim_todos, rec_id, todos[at:])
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
        vol.Optional("importance"): vol.All(int, vol.Range(min=0, max=100)),  # 0 clears
        vol.Optional("archived"): bool,
        vol.Optional("category"): vol.Any("", vol.In(CATEGORY_FILTERS)),  # '' clears
        vol.Optional("direction"): vol.Any("", vol.In(DIRECTIONS)),  # '' = unknown
    }
)
@websocket_api.async_response
async def ws_set_mark(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    ok = await hass.async_add_executor_job(
        db.set_mark,
        msg["recording_id"],
        msg.get("starred"),
        msg.get("note"),
        msg.get("importance"),
        msg.get("archived"),
        msg.get("category"),
        msg.get("direction"),
    )
    if not ok:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    connection.send_result(msg["id"], {})


# ---- audio files the owner does not want to keep ----------------------------


def _folders(hass: HomeAssistant) -> list[str]:
    from .engine import parse_folders

    entry = hass.config_entries.async_loaded_entries(DOMAIN)[0]
    return parse_folders({**entry.data, **entry.options}[CONF_FOLDERS])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/download_link",
        vol.Required("recording_id"): int,
        vol.Optional("format", default="original"): vol.In(["original", "mp3"]),
    }
)
@websocket_api.async_response
async def ws_download_link(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """A short-lived link to save one recording. For MP3 it answers once the file is ready."""
    if _db(hass, connection, msg["id"]) is None:
        return
    path = await recording_file(hass, msg["recording_id"])
    if path is None:
        connection.send_error(msg["id"], "not_found", "녹음 파일을 찾을 수 없어요. 옮겨졌거나 지워졌을 수 있어요.")
        return
    mp3 = msg["format"] == "mp3"
    if mp3:
        try:
            await mp3_file(hass, path)
        except (AudioError, OSError) as err:
            _LOGGER.warning("Recording %d could not be converted to MP3 (%s)", msg["recording_id"], type(err).__name__)
            connection.send_error(msg["id"], "not_converted", "MP3로 바꾸지 못했어요. 원본 받기를 써 주세요.")
            return
    name = download_name(path, mp3)
    url = DOWNLOAD_URL.format(recording_id=msg["recording_id"], filename=name) + ("?format=mp3" if mp3 else "")
    connection.send_result(
        msg["id"],
        {
            "path": async_sign_path(hass, url, DOWNLOAD_LINK_LIFE, refresh_token_id=connection.refresh_token_id),
            "name": name,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/delete_audio",
        vol.Required("recording_id"): int,
        # True also throws away the transcript, summary and memo
        vol.Optional("purge", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_delete_audio(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Delete the audio file of one recording. Only ever done on the owner's click."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rec = await hass.async_add_executor_job(db.get_recording, msg["recording_id"])
    if rec is None:
        connection.send_error(msg["id"], "not_found", "Unknown recording")
        return
    freed = await hass.async_add_executor_job(delete_file, rec["path"], _folders(hass))
    if freed is None:
        connection.send_error(msg["id"], "not_deleted", "The audio file could not be deleted")
        return
    await hass.async_add_executor_job(db.mark_audio_deleted, rec["id"], msg["purge"])
    await hass.async_add_executor_job(_mp3(hass).clear)  # no copy outlives the recording
    _LOGGER.info("Deleted the audio file of recording %d on the owner's request", rec["id"])
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"freed_bytes": freed})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/delete_archived_audio",
        # False only counts what would be deleted
        vol.Optional("confirm", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_delete_archived_audio(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Delete the audio files of every recording that was put away (starred ones stay)."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rows = await hass.async_add_executor_job(db.archived_audio)
    if not msg["confirm"]:
        connection.send_result(
            msg["id"], {"count": len(rows), "bytes": sum(r["size"] or 0 for r in rows), "deleted": False}
        )
        return
    folders = _folders(hass)
    await hass.async_add_executor_job(_mp3(hass).clear)
    count = freed_total = 0
    for row in rows:
        freed = await hass.async_add_executor_job(delete_file, row["path"], folders)
        if freed is None:
            continue
        await hass.async_add_executor_job(db.mark_audio_deleted, row["id"])
        count += 1
        freed_total += freed
    _LOGGER.info("Deleted %d audio files of put-away recordings on the owner's request", count)
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"count": count, "bytes": freed_total, "deleted": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/categories",
        vol.Optional("archived", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_categories(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """How many recordings each category holds."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rows = await hass.async_add_executor_job(db.category_counts, msg["archived"])
    connection.send_result(msg["id"], {"categories": rows})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/taxonomy"})
@callback
def ws_taxonomy(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Every category with its finer kinds and their labels."""
    connection.send_result(msg["id"], {"taxonomy": taxonomy()})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/classify_queue",
        vol.Optional("limit", default=30): vol.All(int, vol.Range(min=1, max=200)),
    }
)
@websocket_api.async_response
async def ws_classify_queue(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Refined recordings that still lack a finer kind or a verdict on who called."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    rows = await hass.async_add_executor_job(db.classify_queue, msg["limit"])
    connection.send_result(msg["id"], {"recordings": rows})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/retranscribe",
        # False only counts the recordings another engine transcribed
        vol.Optional("confirm", default=False): bool,
        # Also the ones this engine wrote before it could tell the voices apart
        vol.Optional("speakers", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_retranscribe(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Transcribe again what an earlier STT engine wrote. Old text stays until replaced."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    engine = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.engine
    if msg["confirm"]:
        # The transcripts are about to be replaced: keep a copy that is never cleaned up.
        await hass.async_add_executor_job(db.keep_backup)
    count = await hass.async_add_executor_job(
        db.mark_redo, engine.stt_entity_id, msg["confirm"], msg["speakers"]
    )
    if msg["confirm"]:
        engine.wake()
        async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"count": count, "queued": msg["confirm"]})


# ---- people, rules, meaning search --------------------------------------------


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/person", vol.Required("who"): _WHO})
@websocket_api.async_response
async def ws_person(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Everything about one person on one page."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    person = await hass.async_add_executor_job(db.person, msg["who"])
    if person is None:
        connection.send_error(msg["id"], "not_found", "Nobody by that name")
        return
    connection.send_result(msg["id"], person)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_rule",
        vol.Required("who"): _WHO,
        # '' removes the rule (and stops an automatic one from coming back)
        vol.Required("rule"): vol.In(["archive", "important", ""]),
    }
)
@websocket_api.async_response
async def ws_set_rule(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    changed = await hass.async_add_executor_job(db.set_rule, msg["who"], msg["rule"] or None)
    async_dispatcher_send(hass, SIGNAL_UPDATED)
    connection.send_result(msg["id"], {"changed": changed})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/rules"})
@websocket_api.async_response
async def ws_rules(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(msg["id"], {"rules": await hass.async_add_executor_job(db.rules)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/people_queue",
        vol.Optional("limit", default=5): vol.All(int, vol.Range(min=1, max=50)),
    }
)
@websocket_api.async_response
async def ws_people_queue(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """People whose page the refine step should write or bring up to date."""
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    connection.send_result(
        msg["id"], {"people": await hass.async_add_executor_job(db.people_queue, msg["limit"])}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_person_digest",
        vol.Required("who"): _WHO,
        vol.Required("digest"): vol.All(str, vol.Length(max=MAX_DIGEST * 2)),
    }
)
@websocket_api.async_response
async def ws_set_person_digest(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    if (db := _db(hass, connection, msg["id"])) is None:
        return
    if not await hass.async_add_executor_job(db.set_person_digest, msg["who"], msg["digest"]):
        connection.send_error(msg["id"], "not_found", "Nobody by that name")
        return
    connection.send_result(msg["id"], {})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/semantic_search",
        vol.Required("query"): vol.All(str, vol.Length(min=1, max=300)),
        vol.Optional("kind"): _KIND,
        vol.Optional("date_from"): _date,
        vol.Optional("date_to"): _date,
        vol.Optional("who"): _WHO,
        vol.Optional("starred", default=False): bool,
        vol.Optional("archived", default=False): bool,
        vol.Optional("min_importance"): _IMPORTANCE,
        vol.Optional("category"): vol.In(CATEGORY_FILTERS),
        vol.Optional("direction"): vol.In(DIRECTIONS),
    }
)
@websocket_api.async_response
async def ws_semantic_search(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Recordings closest in meaning to the query. Needs the embedding server."""
    if _db(hass, connection, msg["id"]) is None:
        return
    engine = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.engine
    if engine.vectors is None:
        connection.send_error(msg["id"], "not_configured", "Meaning search is not set up")
        return
    try:
        found = await engine.semantic_search(
            msg["query"],
            kind=msg.get("kind"),
            date_from=msg.get("date_from"),
            date_to=msg.get("date_to"),
            who=msg.get("who"),
            starred=msg["starred"],
            archived=msg["archived"],
            min_importance=msg.get("min_importance"),
            category=msg.get("category"),
            direction=msg.get("direction"),
        )
    except Exception as err:  # the embedding server is on another machine
        _LOGGER.debug("Meaning search failed: %s", type(err).__name__)
        connection.send_error(msg["id"], "server_down", "The embedding server does not answer")
        return
    connection.send_result(msg["id"], found)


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
