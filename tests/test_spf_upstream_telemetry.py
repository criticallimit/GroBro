import pytest

from grobro.model.growatt_registers import KNOWN_SPF_REGISTERS


@pytest.mark.parametrize("key, register", [
    ("AC_Charger_VA", 15), ("AC_In_VA", 38), ("AC_Discharge_VA", 71),
    ("Battery_Discharge_Watts", 73), ("Battery_Discharge_VA", 75),
])
@pytest.mark.parametrize("raw, expected", [(0, 0), (12345, 1234.5), (123456, 12345.6)])
def test_spf_power_width(key, register, raw, expected):
    reg = KNOWN_SPF_REGISTERS.input_registers[key].growatt
    assert reg.position.register_no == register
    assert reg.position.size == 4
    assert reg.data.parse(raw.to_bytes(4, "big")) == pytest.approx(expected)


@pytest.mark.parametrize("raw, expected", [(-5000, -500), (0, 0), (5000, 500)])
def test_spf_signed_ac_input(raw, expected):
    reg = KNOWN_SPF_REGISTERS.input_registers["AC_Input_Power"].growatt
    assert reg.position.register_no == 36
    assert reg.position.size == 4
    assert reg.data.parse(raw.to_bytes(4, "big", signed=True)) == pytest.approx(expected)
