"""Switching the machine that runs the chosen engine on and off.

On: a Wake-on-LAN packet. Off: a request to an address the owner set (the
server in extras/stt-server answers it and refuses while somebody is signed in).
Only a machine this integration switched on is ever asked to switch off.
No Home Assistant imports: the tests load this file on its own.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import socket

_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
STATE_FILE = "power.json"
WAKE_PORTS = (9, 7)
BROADCAST = "255.255.255.255"

WAKE_GAP = 300  # seconds between two packets
WAKE_TRIES = 4  # packets without an answer before resting
WAKE_REST = 2 * 3600  # seconds to rest after that
IDLE_OFF = 600  # seconds without work before the machine is asked to switch off


def clean_mac(value: object) -> str:
    """'aa-bb-cc-dd-ee-ff' or 'AABBCCDDEEFF' -> 'AA:BB:CC:DD:EE:FF'; '' when it is not one."""
    text = str(value or "").strip()
    if not _MAC.match(text):
        return ""
    digits = re.sub(r"[:-]", "", text).upper()
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def magic_packet(mac: str) -> bytes:
    digits = clean_mac(mac).replace(":", "")
    if not digits:
        raise ValueError("not a MAC address")
    return b"\xff" * 6 + bytes.fromhex(digits) * 16


def send_magic(mac: str) -> None:
    """Blocking: call in an executor."""
    packet = magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in WAKE_PORTS:
            sock.sendto(packet, (BROADCAST, port))


def load_woke(folder: str) -> bool:
    """Did this integration switch the machine on (and not off again)? Kept in a
    file so that a restart of Home Assistant does not leave the machine running."""
    try:
        return bool(json.loads((Path(folder) / STATE_FILE).read_text(encoding="utf-8")).get("woke"))
    except (OSError, ValueError, AttributeError):
        return False


def save_woke(folder: str, woke: bool) -> None:
    try:
        (Path(folder) / STATE_FILE).write_text(json.dumps({"woke": bool(woke)}), encoding="utf-8")
    except OSError:
        pass


class Plan:
    """Decides, once a minute, whether to send a packet or ask for switching off.

    Pure bookkeeping (no clock, no network), so every case can be tested:
    tick() gets the time and what is known and answers 'wake', 'off' or None.
    """

    def __init__(self, can_off: bool, woke: bool = False) -> None:
        self.can_off = can_off
        self.woke = woke  # the machine is on because of our packet
        self.first: float | None = None  # first packet of this attempt to switch on
        self.last: float | None = None
        self.tries = 0
        self.rest_until = 0.0
        self.gave_up = False
        self.asleep = False  # we asked it to switch off
        self.last_use = 0.0

    def waking(self, now: float) -> bool:
        """A packet went out a short while ago: ask the engine often."""
        return self.last is not None and now - self.last < WAKE_GAP + 60

    def waited(self, now: float) -> float:
        """Seconds since the first packet; 0 when none was sent."""
        return 0.0 if self.first is None else now - self.first

    def used(self, now: float) -> None:
        self.last_use = now

    def tick(self, now: float, down: bool, work: bool, allowed: bool = True) -> str | None:
        if not down:
            came_back = self.first is not None
            if came_back:
                self.woke = True
                self.last_use = now
            self.first = self.last = None
            self.tries = 0
            self.rest_until = 0.0
            self.gave_up = False
            self.asleep = False
            if work:
                self.last_use = now
                return None
            if self.woke and self.can_off and now - self.last_use >= IDLE_OFF:
                return "off"
            return None
        if not work or not allowed or now < self.rest_until:
            return None
        if self.last is not None and now - self.last < WAKE_GAP:
            return None
        if self.tries >= WAKE_TRIES:
            self.tries = 0
            self.rest_until = now + WAKE_REST
            self.gave_up = True
            return None
        self.tries += 1
        self.last = now
        if self.first is None:
            self.first = now
        self.asleep = False
        return "wake"

    def off_result(self, status: int | None) -> bool:
        """The answer to the request to switch off (None: nobody answered, so it
        is off already). True when the machine is, or is about to be, off."""
        self.woke = False
        if status is None or 200 <= status < 300:
            self.asleep = True
            return True
        return False  # in use, or it refused: left on, and not asked again
