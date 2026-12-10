"""Build explicitly supplied smart-meter readings for NOAH and NEXA.

Based on GroBro v3.6.2 and upstream issue #258. No automatic writes,
mode changes, retries or MQTT subscriptions are performed here.
"""
import struct

from grobro.model.device_family import is_family
from grobro.model.modbus_function import GrowattModbusFunction, GrowattModbusFunctionMultiple


def make_meter_reading_command(device_id: str, watts: int | None) -> GrowattModbusFunctionMultiple:
    """Positive import, negative export, None withdraws a reading."""
    nexa = is_family(device_id, "nexa")
    if not nexa and not is_family(device_id, "noah"):
        raise ValueError("Smart meter input is only supported for NOAH and NEXA")
    if watts is not None and (type(watts) is not int or not -30000 <= watts <= 30000):
        raise ValueError("Expected integer watts in the range -30000 to 30000")
    if watts is None:
        words = (0, 0, 0)
    else:
        words = (max(0, -watts), max(0, watts), 1)
    start = 309 if nexa else 310
    if nexa:
        words = (0, *words)
    return GrowattModbusFunctionMultiple(
        device_id=device_id,
        function=GrowattModbusFunction.PRESET_MULTIPLE_REGISTER,
        start=start,
        end=312,
        values=struct.pack(f">{len(words)}H", *words),
    )
