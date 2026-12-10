"""NEXA battery telemetry must respect physical sensor encoding and slot count."""
import struct
from types import SimpleNamespace

import pytest

from grobro.ha.performance import _prepare_payload
from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize("key, number", [("battery3Temp", 54), ("battery4Temp", 66)])
def test_nexa_additional_battery_temperature(key, number):
    reg = KNOWN_NEXA_REGISTERS.input_registers[key]
    assert reg.growatt.position.register_no == number
    assert reg.growatt.data.parse(struct.pack("!H", 2981)) == pytest.approx(25.0)
    assert reg.homeassistant.suggested_display_precision == 1


def test_nexa_heater_mask():
    reg = KNOWN_NEXA_REGISTERS.input_registers["heater"]
    assert reg.growatt.position.register_no == 14
    assert reg.growatt.data.parse(struct.pack("!H", 15)) == "All On"


def test_nexa_absent_temperature_and_pack_limit():
    state = SimpleNamespace(payload={
        "battery1Temp": 24.0, "battery2Temp": -273.1,
        "battery3Temp": 25.0, "battery4Temp": 26.0,
    })
    result = _prepare_payload(SimpleNamespace(), state, 3, KNOWN_NEXA_REGISTERS)
    assert result == {"battery1Temp": 24.0, "battery2Temp": None, "battery3Temp": 25.0}
