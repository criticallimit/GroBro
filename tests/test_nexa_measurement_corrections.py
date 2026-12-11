"""NEXA measurement corrections from upstream 582666a8, without control changes."""
import struct

import pytest

from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize(
    "key, register_no, raw, expected, unit",
    [
        ("register_110", 110, 30100, 1.0, "A"),
        ("register_111", 111, 31000, 100.0, "W"),
        ("register_112", 112, 520, 52.0, "V"),
        ("register_114", 114, 4500, 450.0, "V"),
        ("onGridPower", 116, 29000, -100.0, "W"),
        ("register_117", 117, 29900, -1.0, "A"),
    ],
)
def test_nexa_electrical_scaling(key, register_no, raw, expected, unit):
    reg = KNOWN_NEXA_REGISTERS.input_registers[key]
    assert reg.growatt.position.register_no == register_no
    assert reg.homeassistant.unit_of_measurement == unit
    assert reg.growatt.data.parse(struct.pack("!H", raw)) == pytest.approx(expected)


@pytest.mark.parametrize(
    "key, register_no",
    [("eacToday", 71), ("eacMonth", 73), ("eacYear", 75), ("eacTotal", 77)],
)
def test_nexa_energy_counter_uses_both_words(key, register_no):
    reg = KNOWN_NEXA_REGISTERS.input_registers[key]
    assert reg.growatt.position.register_no == register_no
    assert reg.growatt.position.size == 4
    assert reg.homeassistant.unit_of_measurement == "kWh"
    assert reg.growatt.data.parse(struct.pack("!HH", 1, 5)) == pytest.approx(6554.1)
