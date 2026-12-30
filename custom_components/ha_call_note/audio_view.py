"""Stream a recording to the panel's <audio> player.

The panel asks Home Assistant to sign this URL (auth/sign_path) because an
<audio> element cannot send the bearer token. aiohttp's FileResponse answers
Range requests, so the player can jump anywhere in a three-hour file without
downloading it first.

A second URL sends the same recording as a file to keep, untouched or as MP3.
Its last part is the file name, because Android's download manager may take the
name from there. ha_call_note/download_link signs it.
"""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import web

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.core import HomeAssistant

from .audio import AudioError
from .const import CONF_FOLDERS, DOMAIN
from .downloads import attachment_header, download_name
from .engine import parse_folders
from .scanner import playable_path

AUDIO_URL = f"/api/{DOMAIN}/audio/{{recording_id}}"
DOWNLOAD_URL = f"/api/{DOMAIN}/download/{{recording_id}}/{{filename}}"

_CONTENT_TYPES = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
    ".3gp": "audio/3gpp",
}


async def recording_file(hass: HomeAssistant, rec_id: int) -> str | None:
    """Path of a recording's file, when it is there and inside a watched folder."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        return None
    entry = entries[0]
    rec = await hass.async_add_executor_job(entry.runtime_data.db.get_recording, rec_id)
    if rec is None:
        return None
    folders = parse_folders({**entry.data, **entry.options}[CONF_FOLDERS])
    return await hass.async_add_executor_job(playable_path, rec["path"], folders)


async def mp3_file(hass: HomeAssistant, path: str) -> str:
    """The recording as MP3, converted now unless that was just done."""
    maker = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.mp3
    return await maker.get(get_ffmpeg_manager(hass).binary, path)


async def _requested_file(request: web.Request, recording_id: str) -> str | web.Response:
    if not request[KEY_HASS_USER].is_admin:
        return web.Response(status=HTTPStatus.FORBIDDEN)
    try:
        path = await recording_file(request.app[KEY_HASS], int(recording_id))
    except ValueError:
        path = None
    return path or web.Response(status=HTTPStatus.NOT_FOUND)


def _send(path: str, **headers: str) -> web.FileResponse:
    ext = path[path.rfind(".") :].lower() if "." in path else ""
    return web.FileResponse(
        path,
        headers={
            "Content-Type": _CONTENT_TYPES.get(ext, "application/octet-stream"),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            **headers,
        },
    )


class CallNoteAudioView(HomeAssistantView):
    """GET /api/ha_call_note/audio/<id> — admin only, files under watched folders only."""

    url = AUDIO_URL
    name = f"api:{DOMAIN}:audio"
    requires_auth = True

    async def get(self, request: web.Request, recording_id: str) -> web.StreamResponse:
        path = await _requested_file(request, recording_id)
        return path if isinstance(path, web.Response) else _send(path)


class CallNoteDownloadView(HomeAssistantView):
    """GET /api/ha_call_note/download/<id>/<name>[?format=mp3] — same checks as playback."""

    url = DOWNLOAD_URL
    name = f"api:{DOMAIN}:download"
    requires_auth = True

    async def get(self, request: web.Request, recording_id: str, filename: str) -> web.StreamResponse:
        path = await _requested_file(request, recording_id)
        if isinstance(path, web.Response):
            return path
        mp3 = request.query.get("format") == "mp3"
        name = download_name(path, mp3)  # never the name that was asked for
        if mp3:
            try:
                path = await mp3_file(request.app[KEY_HASS], path)
            except (AudioError, OSError):
                return web.Response(status=HTTPStatus.INTERNAL_SERVER_ERROR)
        return _send(path, **{"Content-Disposition": attachment_header(name)})
