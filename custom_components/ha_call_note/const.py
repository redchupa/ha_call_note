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

DEFAULT_LANGUAGE = "ko"
DEFAULT_SCAN_INTERVAL = 10  # minutes
DEFAULT_ACTIVE_START = 0
DEFAULT_ACTIVE_END = 0  # start == end means "any time"

AUDIO_EXTENSIONS = (".m4a", ".mp3", ".amr", ".3gp", ".aac", ".ogg", ".opus", ".wav", ".flac")

SIGNAL_UPDATED = f"{DOMAIN}_updated"
EVENT_TRANSCRIBED = f"{DOMAIN}_transcribed"

SERVICE_RESCAN = "rescan"
SERVICE_RETRANSCRIBE = "retranscribe"
SERVICE_RETRY_ERRORS = "retry_errors"
ATTR_RECORDING_ID = "recording_id"

# Sponsor metadata shown on the device page (intentional, see MASTER_PLAN).
DEVICE_MANUFACTURER = "우*만"
DEVICE_MODEL = "토스 1000-1261-7813"
DEVICE_SW_VERSION = "커피 한잔은 사랑입니다"

VERSION = "0.10.0"
PANEL_URL = "call-note"
PANEL_TITLE = "통화 노트"
PANEL_ICON = "mdi:phone-message"
