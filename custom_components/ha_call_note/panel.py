"""Sidebar panel "통화 노트" (admin only)."""

from __future__ import annotations

import os

from homeassistant.components.frontend import async_remove_panel as frontend_remove_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.core import HomeAssistant

from .const import DOMAIN, PANEL_ICON, PANEL_TITLE, PANEL_URL, VERSION

STATIC_URL = f"/{DOMAIN}_static"
_STATIC_KEY = f"{DOMAIN}_static_registered"
_PANEL_KEY = f"{DOMAIN}_panel_registered"


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Register the sidebar panel (and, once per run, its static files)."""
    if hass.data.get(_PANEL_KEY):
        return
    # aiohttp routes cannot be removed, so static files are registered only once.
    if not hass.data.get(_STATIC_KEY):
        frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, frontend_dir, False)]
        )
        hass.data[_STATIC_KEY] = True
    await async_register_panel(
        hass,
        webcomponent_name="ha-call-note-panel",
        frontend_url_path=PANEL_URL,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=f"{STATIC_URL}/panel.js?v={VERSION}",
        require_admin=True,
    )
    hass.data[_PANEL_KEY] = True


def async_remove_panel(hass: HomeAssistant) -> None:
    if hass.data.pop(_PANEL_KEY, None):
        frontend_remove_panel(hass, PANEL_URL)
