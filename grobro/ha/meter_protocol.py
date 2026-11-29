"""External meter protocol; no network activity or implicit device writes."""

from __future__ import annotations

import json
import math
import struct

from grobro.model.device_family import uses_noah_protocol
from grobro.model.modbus_function import GrowattModbusFunctionMultiple
from grobro.model.modbus_message import GrowattModbusFunction


def parse_meter_payload(payload: bytes, json_path: str = "") -> float | None:
    """Parse a finite power measurement in watts, never a boolean."""
    if len(payload) > 65536:
        return None
    try:
        value = json.loads(payload.decode().strip())
        for key in filter(None, json_path.split(".")):
            if isinstance(value, dict):
                value = value.get(key)
            elif isinstance(value, list) and key.isascii() and key.isdigit():
                value = value[int(key)]
            else:
                return None
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        watts = float(value)
        return watts if math.isfinite(watts) and abs(watts) <= 65535 else None
    except (UnicodeError, ValueError, TypeError, IndexError, OverflowError, RecursionError):
        return None


def make_meter_reading_command(device_id: str, watts: int | None) -> GrowattModbusFunctionMultiple:
    """Positive import, negative export; None releases external meter control."""
    if not uses_noah_protocol(device_id):
        raise ValueError("External meter requires NOAH or NEXA")
    if watts is None:
        values = (0, 0, 0)
    else:
        if isinstance(watts, bool) or not isinstance(watts, int) or abs(watts) > 65535:
            raise ValueError("Invalid external meter power")
        values = (max(0, -watts), max(0, watts), 1)
    return GrowattModbusFunctionMultiple(
        device_id=device_id,
        function=GrowattModbusFunction.PRESET_MULTIPLE_REGISTER,
        start=310,
        end=312,
        values=struct.pack(">3H", *values),
    )
