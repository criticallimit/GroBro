"""NEXA raw battery alarm and protection words, without inferred bit meanings."""
import struct
from types import SimpleNamespace

import pytest

from grobro.ha.performance import _prepare_payload
from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize("key, number", [
    ("batteryFaults", 15),
    ("battery1Alarm", 31), ("battery1Protection", 32),
    ("battery2Alarm", 43), ("battery2Protection", 44),
    ("battery3Alarm", 55), ("battery3Protection", 56),
    ("battery4Alarm", 67), ("battery4Protection", 68),
])
def test_nexa_raw_battery_diagnostics(key, number):
    entry = KNOWN_NEXA_REGISTERS.input_registers[key]
    assert entry.growatt.position.register_no == number
    assert entry.growatt.data.parse(struct.pack("!H", 0x0021)) == 0x0021
    assert entry.homeassistant.publish is True


def test_nexa_battery_alarm_payload_respects_slot_limit():
    state = SimpleNamespace(payload={
        "batteryFaults": 2, "battery1Alarm": 0, "battery2Protection": 32,
        "battery3Alarm": 99,
    })
    result = _prepare_payload(SimpleNamespace(), state, 2, KNOWN_NEXA_REGISTERS)
    assert result == {"batteryFaults": 2, "battery1Alarm": 0, "battery2Protection": 32}
    assert not any(f"battery{n}Fault" in KNOWN_NEXA_REGISTERS.input_registers for n in range(1, 5))
