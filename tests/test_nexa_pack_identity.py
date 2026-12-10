"""NEXA pack identity as observed in upstream issue #257."""
import pytest

from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize("slot, register", [(1, 21), (2, 33), (3, 45), (4, 57)])
def test_nexa_serial_register(slot, register):
    entry = KNOWN_NEXA_REGISTERS.input_registers[f"battery{slot}Serial"]
    assert entry.growatt.position.register_no == register
    assert entry.growatt.position.size == 16
    assert entry.homeassistant.publish is True
    assert entry.growatt.data.parse(b"0PVP000PACKA001\x00") == "0PVP000PACKA001"
    assert entry.growatt.data.parse(bytes(16)) == ""
