import pytest

from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize("key, register, raw, expected", [
    ("internalFaults", 2, 4, 4),
    ("gridFaults", 3, 8, 8),
    ("outputFaults", 4, 16, 16),
    ("meterConnected", 6, 1, 1),
    ("offGridModeActive", 18, 1, 1),
    ("meterPower", 19, 30282, 282),
    ("meterPower", 19, 29966, -34),
    ("meterPower", 19, 0, None),
    ("batteryDischargeEnergyToday", 79, 12, 1.2),
    ("batteryChargeEnergyToday", 80, 15, 1.5),
    ("acOutputEnergyToday", 82, 24, 2.4),
    ("smartPlugConnected", 88, 1, 1),
    ("smartPlugPower", 89, 350, 350),
    ("offGridVoltage", 109, 2300, 230),
    ("inverterTemp", 113, 2981, 25),
    ("batteryCurrent", 118, 30100, 10),
])
def test_nexa_additional_telemetry(key, register, raw, expected):
    reg = KNOWN_NEXA_REGISTERS.input_registers[key]
    assert reg.growatt.position.register_no == register
    assert reg.growatt.position.size == 2
    assert reg.homeassistant.publish
    assert reg.growatt.data.parse(raw.to_bytes(2, "big")) == expected
