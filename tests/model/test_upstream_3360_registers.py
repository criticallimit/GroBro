import struct

import pytest

from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS, KNOWN_SPF_REGISTERS


@pytest.mark.parametrize("name,register,raw,expected", [
    ("internalFaults", 2, 4, 4),
    ("gridFaults", 3, 8, 8),
    ("outputFaults", 4, 16, 16),
    ("meterConnected", 6, 1, 1),
    ("offGridModeActive", 18, 1, 1),
    ("meterPower", 19, 30250, 250),
    ("meterPower", 19, 29750, -250),
    ("meterPower", 19, 30000, 0),
    ("batteryDischargeEnergyToday", 79, 125, 12.5),
    ("batteryChargeEnergyToday", 80, 52, 5.2),
    ("acOutputEnergyToday", 82, 19, 1.9),
    ("offGridVoltage", 109, 2301, 230.1),
    ("batteryCurrent", 118, 30100, 10),
    ("batteryFaults", 15, 2, 2),
    ("smartPlugConnected", 88, 1, 1),
    ("smartPlugPower", 89, 180, 180),
])
def test_nexa_read_only_telemetry(name, register, raw, expected):
    entry = KNOWN_NEXA_REGISTERS.input_registers[name]
    assert entry.growatt.position.register_no == register
    assert entry.growatt.data.parse(struct.pack(">H", raw)) == pytest.approx(expected)
    assert entry.homeassistant.publish is True


@pytest.mark.parametrize("name,register,size", [
    ("Export_Today", 45, 2),
    ("Export_Total", 46, 4),
    ("PV2_Energy_Today", 52, 4),
    ("PV2_Energy_Total", 54, 4),
    ("Total_Charge_Current", 83, 2),
    ("Total_Discharge_Current", 84, 2),
    ("Output_Discharge_Today", 85, 4),
    ("Output_Discharge_Total", 87, 4),
    ("Generator_Energy_Today", 92, 4),
    ("Generator_Energy_Total", 94, 4),
    ("Generator_Power", 96, 2),
    ("Generator_Voltage", 97, 2),
    ("Battery_Charge_Today", 98, 4),
    ("Battery_Charge_Total", 100, 4),
])
def test_spf_read_only_telemetry(name, register, size):
    entry = KNOWN_SPF_REGISTERS.input_registers[name]
    assert entry.growatt.position.register_no == register
    assert entry.growatt.position.size == size
    raw = 70000 if size == 4 else 230
    scale = 1 if name == "Generator_Power" else 0.1
    assert entry.growatt.data.parse(raw.to_bytes(size, "big")) == pytest.approx(raw * scale)
    assert entry.homeassistant.publish is True
