"""Smart meter command construction, without connecting to any device."""
import struct

import pytest

from grobro.ha.meter_reading import make_meter_reading_command
from grobro.model.modbus_function import GrowattModbusFunction, GrowattModbusFunctionMultiple


@pytest.mark.parametrize("device,start", [("0PVP0000TEST0001", 310), ("0HVR0000TEST0001", 309)])
@pytest.mark.parametrize("watts,words", [(None, (0, 0, 0)), (0, (0, 0, 1)), (-400, (400, 0, 1)), (63, (0, 63, 1))])
def test_meter_write_block(device, start, watts, words):
    cmd = make_meter_reading_command(device, watts)
    assert cmd.function == GrowattModbusFunction.PRESET_MULTIPLE_REGISTER
    assert (cmd.start, cmd.end) == (start, 312)
    expected = (0, *words) if start == 309 else words
    assert cmd.values == struct.pack(f">{len(expected)}H", *expected)
    decoded = GrowattModbusFunctionMultiple.parse_grobro(cmd.build_grobro())
    assert decoded is not None
    assert decoded.values == cmd.values


@pytest.mark.parametrize("value", [True, 1.5, -30001, 30001, "12", float("nan")])
def test_invalid_reading_is_rejected(value):
    with pytest.raises(ValueError):
        make_meter_reading_command("0PVP0000TEST0001", value)


def test_unsupported_family_rejected():
    with pytest.raises(ValueError):
        make_meter_reading_command("QMN000ABC1D2E3FG", 100)
