"""NEXA weekday register codec (upstream GroBro v3.6.2).

A zero weekday mask means every day, not no days. Bits outside the
weekday field are not understood and must survive an individual edit.
This module is deliberately independent of MQTT and existing controls.
"""
from grobro.model.device_family import is_family

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_BITS = 0x7F


def weekday_register(device_id: str, slot: int) -> int:
    if not is_family(device_id, "nexa"):
        raise ValueError("Weekday masks are only supported on NEXA")
    if type(slot) is not int or not 1 <= slot <= 9:
        raise ValueError("Invalid NEXA time slot")
    return 342 + 2 * (slot - 1)


def _validate_word(word: int) -> None:
    if type(word) is not int or not 0 <= word <= 0xFFFF:
        raise ValueError("A confirmed 16-bit weekday register is required")


def decode_weekdays(word: int) -> dict[str, bool]:
    _validate_word(word)
    mask = word & WEEKDAY_BITS
    effective = mask or WEEKDAY_BITS
    return {day: bool(effective & (1 << bit)) for bit, day in enumerate(WEEKDAYS)}


def change_weekday(word: int, day: str, enabled: bool) -> int:
    """Preserve unrelated bits; refuse to turn off the last active day."""
    _validate_word(word)
    if day not in WEEKDAYS or type(enabled) is not bool:
        raise ValueError("Invalid weekday change")
    mask = (word & WEEKDAY_BITS) or WEEKDAY_BITS
    bit = 1 << WEEKDAYS.index(day)
    updated = (mask | bit) if enabled else (mask & ~bit)
    if not updated:
        raise ValueError("Cannot disable the final day: zero means every day")
    if updated == mask:
        return word
    return (word & ~WEEKDAY_BITS) | updated
