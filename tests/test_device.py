"""The device registry entry carries plain details (HACS review).

Manufacturer is the project's name, model is "Service" and sw_version is the
integration's version. The identifier (the config entry id) stays as it was,
so Home Assistant updates the device an older release made instead of making
a new one. sensor.py needs Home Assistant, so its DeviceInfo is read with ast.
"""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "ha_call_note"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"hcn_dev_{name}", COMP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


const = _load("const")


def test_version_matches_manifest():
    manifest = json.loads((COMP / "manifest.json").read_text(encoding="utf-8"))
    assert const.VERSION == manifest["version"]


def test_device_details_are_plain():
    assert (const.DEVICE_MANUFACTURER, const.DEVICE_MODEL) == ("Call Note", "Service")
    assert not hasattr(const, "DEVICE_SW_VERSION")


def test_sensor_device_uses_the_constants_and_keeps_its_identifier():
    tree = ast.parse((COMP / "sensor.py").read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "DeviceInfo"
    ]
    assert len(calls) == 1
    kwargs = {kw.arg: ast.unparse(kw.value) for kw in calls[0].keywords}
    assert kwargs["identifiers"] == "{(DOMAIN, entry.entry_id)}"
    assert kwargs["manufacturer"] == "DEVICE_MANUFACTURER"
    assert kwargs["model"] == "DEVICE_MODEL"
    assert kwargs["sw_version"] == "VERSION"
