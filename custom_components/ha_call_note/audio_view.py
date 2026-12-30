"""Stream a recording to the panel's <audio> player.

The panel asks Home Assistant to sign this URL (auth/sign_path) because an
<audio> element cannot send the bearer token. aiohttp's FileResponse answers
Range requests, so the player can jump anywhere in a three-hour file without
downloading it first.

With ?download=1 the same file is sent as an attachment, untouched and under
its own name ("원본 받기"). The query is part of what gets signed.
"""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import web

from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView

from .const import CONF_FOLDERS, DOMAIN
from .engine import parse_folders
from .scanner import attachment_header, playable_path

AUDIO_URL = f"/api/{DOMAIN}/audio/{{recording_id}}"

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


class CallNoteAudioView(HomeAssistantView):
    """GET /api/ha_call_note/audio/<id> — admin only, files under watched folders only."""

    url = AUDIO_URL
    name = f"api:{DOMAIN}:audio"
    requires_auth = True

    async def get(self, request: web.Request, recording_id: str) -> web.StreamResponse:
        user = request[KEY_HASS_USER]
        if not user.is_admin:
            return web.Response(status=HTTPStatus.FORBIDDEN)
        try:
            rec_id = int(recording_id)
        except ValueError:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        hass = request.app[KEY_HASS]
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        entry = entries[0]
        rec = await hass.async_add_executor_job(entry.runtime_data.db.get_recording, rec_id)
        if rec is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        folders = parse_folders({**entry.data, **entry.options}[CONF_FOLDERS])
        path = await hass.async_add_executor_job(playable_path, rec["path"], folders)
        if path is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        ext = path[path.rfind(".") :].lower() if "." in path else ""
        headers = {
            "Content-Type": _CONTENT_TYPES.get(ext, "application/octet-stream"),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if request.query.get("download") == "1":
            headers["Content-Disposition"] = attachment_header(path)
        return web.FileResponse(path, headers=headers)
