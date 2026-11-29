import struct

import pytest

from grobro.ha.meter_protocol import make_meter_reading_command, parse_meter_payload


@pytest.mark.parametrize("payload,path,expected", [
    (b"125.5", "", 125.5),
    (b"-250", "", -250),
    (b'{"em":[{"power":-80}]}', "em.0.power", -80),
    (b'"0"', "", 0),
    (b"true", "", None),
    (b"NaN", "", None),
    (b"Infinity", "", None),
    (b"65536", "", None),
    (b'{"em":[]}', "em.0.power", None),
    (b"null", "", None),
    (b"\xff", "", None),
])
def test_meter_payload(payload, path, expected):
    assert parse_meter_payload(payload, path) == expected


@pytest.mark.parametrize("device", ["0PVPTEST", "0HVRTEST"])
@pytest.mark.parametrize("watts,words", [
    (250, (0, 250, 1)),
    (-250, (250, 0, 1)),
    (0, (0, 0, 1)),
    (None, (0, 0, 0)),
    (65535, (0, 65535, 1)),
])
def test_meter_command(device, watts, words):
    command = make_meter_reading_command(device, watts)
    assert (command.start, command.end) == (310, 312)
    assert command.values == struct.pack(">3H", *words)


@pytest.mark.parametrize("device,watts", [
    ("QMNTEST", 100), ("0PVPTEST", 65536), ("0PVPTEST", True),
    ("0HVRTEST", -65536), ("0HVRTEST", 1.5),
])
def test_invalid_meter_commands(device, watts):
    with pytest.raises(ValueError):
        make_meter_reading_command(device, watts)
