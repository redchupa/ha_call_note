"""Switching the engine's machine on when work waits and off when it is done."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parent.parent / "custom_components" / "ha_call_note" / "power.py"
_spec = importlib.util.spec_from_file_location("call_note_power", _PATH)
power = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(power)

MAC = "AA:BB:CC:DD:EE:FF"


def test_mac_is_read_in_any_usual_spelling():
    assert power.clean_mac("aa-bb-cc-dd-ee-ff") == MAC
    assert power.clean_mac(" aabbccddeeff ") == MAC
    for bad in ("", None, "AA:BB:CC:DD:EE", "zz:bb:cc:dd:ee:ff", "192.0.2.1", "AA:BB:CC:DD:EE:FF:00"):
        assert power.clean_mac(bad) == ""


def test_magic_packet():
    packet = power.magic_packet(MAC)
    assert len(packet) == 102 and packet[:6] == b"\xff" * 6
    assert packet[6:12] == bytes.fromhex("AABBCCDDEEFF") and packet[-6:] == packet[6:12]
    with pytest.raises(ValueError):
        power.magic_packet("nope")


def test_a_new_recording_switches_the_machine_on_and_off_again():
    plan = power.Plan(can_off=True)
    t = 1000.0
    assert plan.tick(t, down=True, work=False) is None  # nothing waits: stays off
    assert plan.tick(t + 60, down=True, work=True) == "wake"
    assert plan.waking(t + 120) and plan.waited(t + 120) == 60
    assert plan.tick(t + 120, down=True, work=True) is None  # booting: no second packet yet
    # It answers: the work is done there.
    assert plan.tick(t + 240, down=False, work=True) is None and plan.woke
    assert plan.tick(t + 300, down=False, work=False) is None  # only just finished
    plan.used(t + 400)  # a piece was transcribed in between
    assert plan.tick(t + 400 + power.IDLE_OFF - 1, down=False, work=False) is None
    assert plan.tick(t + 400 + power.IDLE_OFF, down=False, work=False) == "off"
    assert plan.off_result(200) and plan.asleep and not plan.woke
    # Off now. The next recording starts it again.
    assert plan.tick(t + 5000, down=True, work=False) is None
    assert plan.tick(t + 5060, down=True, work=True) == "wake" and not plan.asleep


def test_a_machine_the_owner_switched_on_is_never_switched_off():
    plan = power.Plan(can_off=True)
    for minute in range(120):
        assert plan.tick(minute * 60.0, down=False, work=False) is None


def test_without_an_address_to_ask_it_stays_on():
    plan = power.Plan(can_off=False)
    assert plan.tick(0, down=True, work=True) == "wake"
    assert plan.tick(200, down=False, work=False) is None
    assert plan.tick(200 + 10 * power.IDLE_OFF, down=False, work=False) is None


def test_somebody_is_using_the_machine():
    plan = power.Plan(can_off=True, woke=True)
    plan.used(0)
    assert plan.tick(power.IDLE_OFF, down=False, work=False) == "off"
    assert not plan.off_result(409) and not plan.asleep
    # Refused once: not asked again until we switch it on ourselves another time.
    assert plan.tick(10 * power.IDLE_OFF, down=False, work=False) is None


def test_it_was_switched_off_by_hand_meanwhile():
    plan = power.Plan(can_off=True, woke=True)
    plan.used(0)
    assert plan.tick(power.IDLE_OFF, down=False, work=False) == "off"
    assert plan.off_result(None) and plan.asleep  # nobody answered: it is off


def test_the_machine_does_not_come_on():
    plan = power.Plan(can_off=True)
    sent, t = 0, 0.0
    while t < 3600:
        if plan.tick(t, down=True, work=True) == "wake":
            sent += 1
        t += 60
    assert sent == power.WAKE_TRIES and plan.gave_up
    assert plan.waited(t) >= 900  # the stand-in engine may take over by now
    # After the rest it tries again.
    assert plan.tick(t + power.WAKE_REST, down=True, work=True) == "wake"


def test_outside_the_allowed_hours_no_packet():
    plan = power.Plan(can_off=True)
    assert plan.tick(0, down=True, work=True, allowed=False) is None
    assert plan.tick(60, down=True, work=True, allowed=True) == "wake"


def test_state_survives_a_restart(tmp_path):
    assert power.load_woke(str(tmp_path)) is False
    power.save_woke(str(tmp_path), True)
    assert power.load_woke(str(tmp_path)) is True
    (tmp_path / power.STATE_FILE).write_text("not json", encoding="utf-8")
    assert power.load_woke(str(tmp_path)) is False
