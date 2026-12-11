import pytest

from grobro.model.growatt_registers import KNOWN_MOD_REGISTERS


@pytest.mark.parametrize("key, register", [
    ("Ppv", 3001), ("Ppv1", 3005), ("Ppv2", 3009),
    ("Ppv3", 3013), ("Ppv4", 3017),
])
@pytest.mark.parametrize("raw, expected", [(0, 0), (12345, 1234.5), (123456, 12345.6)])
def test_mod_pv_power_width(key, register, raw, expected):
    reg = KNOWN_MOD_REGISTERS.input_registers[key].growatt
    assert reg.position.register_no == register
    assert reg.position.size == 4
    assert reg.data.parse(raw.to_bytes(4, "big")) == pytest.approx(expected)
