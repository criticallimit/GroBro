import pytest

from grobro.model.growatt_registers import KNOWN_NOAH_REGISTERS, GrowattRegisterDataType


@pytest.mark.parametrize("raw, expected", [(30282, 282), (30000, 0), (29966, -34), (0, None)])
def test_meter_power(raw, expected):
    reg = KNOWN_NOAH_REGISTERS.input_registers["meter_power"]
    assert reg.growatt.position.register_no == 19
    assert reg.growatt.position.size == 2
    assert reg.homeassistant.publish
    assert reg.homeassistant.unit_of_measurement == "W"
    assert reg.growatt.data.parse(raw.to_bytes(2, "big")) == expected


def test_sentinel_is_opt_in():
    data = GrowattRegisterDataType.model_validate({"data_type": "FLOAT", "float_options": {"delta": -30000, "multiplier": 1}})
    assert data.parse(b"\x00\x00") == -30000
    reg = KNOWN_NOAH_REGISTERS.input_registers["charging_discharging"].growatt
    assert reg.position.register_no == 11
    assert reg.data.parse((30000).to_bytes(2, "big")) == 0
