"""Where refined results may go: notify targets and the "only recent recordings" window.

Pure helpers (no Home Assistant imports), so that the options form, the panel's
settings and the tests share one set of rules.
"""

from __future__ import annotations

from typing import Any

DEFAULT_PUSH_HOURS = 24
MAX_PUSH_HOURS = 24 * 365
MAX_NOTIFY_TARGETS = 8

# Not places to send a message to: the generic action for notify entities.
_NOT_TARGETS = {"send_message"}


def notify_targets(value: Any) -> list[str]:
    """The chosen notify targets as a list. Older versions stored one name as text."""
    if not value:
        return []
    items = [value] if isinstance(value, str) else list(value)
    seen: list[str] = []
    for item in items:
        name = str(item).strip()
        if name and name not in seen:
            seen.append(name)
    return seen[:MAX_NOTIFY_TARGETS]


def bad_notify_targets(value: Any) -> bool:
    return any(
        not name.startswith("notify.") or len(name) <= 7 or name.split(".", 1)[1] in _NOT_TARGETS
        for name in notify_targets(value)
    )


def push_hours(value: Any) -> int:
    """How old a recording may be for its to-dos, appointments and notice to be sent."""
    try:
        hours = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PUSH_HOURS
    return max(1, min(MAX_PUSH_HOURS, hours)) if hours else DEFAULT_PUSH_HOURS


def notify_choices(
    entities: list[tuple[str, str]], services: list[str], chosen: Any = None
) -> list[dict[str, str]]:
    """What can be picked as a notify target: notify entities and notify actions
    (phones of the mobile app are actions). What is already chosen stays in the
    list even when it is not there right now (a phone that is switched off)."""
    found: dict[str, str] = {}
    for entity_id, name in entities:
        found[entity_id] = f"{name} ({entity_id})" if name and name != entity_id else entity_id
    for service in services:
        if service in _NOT_TARGETS:
            continue
        found.setdefault(f"notify.{service}", f"notify.{service}")
    for name in notify_targets(chosen):
        found.setdefault(name, f"{name} (지금은 없음)")
    return [{"value": key, "label": label} for key, label in sorted(found.items(), key=lambda kv: kv[1].lower())]
