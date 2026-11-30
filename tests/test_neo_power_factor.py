import pytest

from grobro.model.growatt_registers import KNOWN_NEO_REGISTERS


@pytest.mark.parametrize("raw, expected", [(0, 0), (9500, 0.95), (10000, 1), (19500, 0.95), (20000, 1), (20001, None), (65535, None)])
def test_neo_power_factor(raw, expected):
    reg = KNOWN_NEO_REGISTERS.input_registers["IPF"]
    assert reg.growatt.position.register_no == 3100
    assert reg.growatt.position.size == 2
    assert reg.homeassistant.name == "Inverter output PF now"
    assert reg.homeassistant.publish
    assert reg.growatt.data.parse(raw.to_bytes(2, "big")) == expected


@pytest.mark.parametrize("raw", [b"", b"\x01", b"\x00\x00\x00\x01"])
def test_neo_power_factor_rejects_wrong_width(raw):
    assert KNOWN_NEO_REGISTERS.input_registers["IPF"].growatt.data.parse(raw) is None
