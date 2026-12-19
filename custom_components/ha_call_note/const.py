"""Constants for Call Note."""

from __future__ import annotations

DOMAIN = "ha_call_note"

CONF_STT_ENTITY = "stt_entity"
CONF_FOLDERS = "folders"
CONF_LANGUAGE = "language"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ACTIVE_START = "active_start"
CONF_ACTIVE_END = "active_end"
CONF_DB_DIR = "db_dir"
CONF_TODO_ENTITY = "todo_entity"
CONF_FALLBACK_STT = "fallback_stt_entity"
CONF_CALENDAR_ENTITY = "calendar_entity"
CONF_NOTIFY = "notify_target"
CONF_NOTIFY_MIN = "notify_min_importance"
CONF_PUSH_HOURS = "push_hours"
CONF_PURGE_DAYS = "purge_days"
CONF_EMBED_URL = "embed_url"
CONF_EMBED_MODEL = "embed_model"
CONF_RERANK_URL = "rerank_url"
CONF_WAKE_MAC = "wake_mac"
CONF_POWER_OFF_URL = "power_off_url"

# Read each time they are used, so changing them does not restart the engine.
LIVE_OPTIONS = (CONF_TODO_ENTITY, CONF_CALENDAR_ENTITY, CONF_NOTIFY, CONF_NOTIFY_MIN, CONF_PUSH_HOURS)

DEFAULT_LANGUAGE = "ko"
DEFAULT_SCAN_INTERVAL = 10  # minutes
DEFAULT_ACTIVE_START = 0
DEFAULT_ACTIVE_END = 0  # start == end means "any time"
DEFAULT_NOTIFY_MIN = 76
DEFAULT_EMBED_MODEL = "multilingual-e5-large"
MIN_PURGE_DAYS = 7  # the put-away box is never emptied sooner than this

AUDIO_EXTENSIONS = (".m4a", ".mp3", ".amr", ".3gp", ".aac", ".ogg", ".opus", ".wav", ".flac")

SIGNAL_UPDATED = f"{DOMAIN}_updated"
EVENT_TRANSCRIBED = f"{DOMAIN}_transcribed"

SERVICE_RESCAN = "rescan"
SERVICE_RETRANSCRIBE = "retranscribe"
SERVICE_RETRY_ERRORS = "retry_errors"
ATTR_RECORDING_ID = "recording_id"

# The device registry entry describes the integration plainly: the project's
# name, the kind of device, and VERSION below as sw_version. Sponsor links
# belong in the README only (HACS review).
DEVICE_MANUFACTURER = "Call Note"
DEVICE_MODEL = "Service"

VERSION = "0.16.1"
PANEL_URL = "call-note"
PANEL_TITLE = "통화 노트"
PANEL_ICON = "mdi:phone-message"
