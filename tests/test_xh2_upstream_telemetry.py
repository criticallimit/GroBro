import pytest

from grobro.model.growatt_registers import KNOWN_XH2_REGISTERS


# Reference words from upstream test_xh2_registers.py, MIN 6000TL-XH.
@pytest.mark.parametrize("key, register, raw, expected", [
    ("Vbat", 3169, 21294, 212.94),
    ("Ibat", 3170, 22, 2.2),
    ("Ibat", 3170, 65514, -2.2),
    ("SOC", 3171, 93, 93),
    ("Vbus1", 3172, 3928, 392.8),
    ("Vbus2", 3173, 2007, 200.7),
    ("Ibb", 3174, 10, 1),
    ("Illc", 3175, 10, 1),
    ("TempA", 3176, 264, 26.4),
    ("TempB", 3177, 0, 0),
    ("Pdischr", 3178, 4950, 495),
    ("Pchr", 3180, 0, 0),
    ("FaultCode", 3167, 0, 0),
    ("WarnCode", 3168, 0, 0),
    ("BMS_BatteryCurr", 3217, 65306, -2.3),
])
def test_xh2_corrected_telemetry(key, register, raw, expected):
    reg = KNOWN_XH2_REGISTERS.input_registers[key].growatt
    assert reg.position.register_no == register
    assert reg.data.parse(raw.to_bytes(reg.position.size, "big")) == pytest.approx(expected)
