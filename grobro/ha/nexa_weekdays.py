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


class WeekdayWriteSequence:
    """Serialize edits against a confirmed full register word.

    The caller must send at most one write at a time and request a readback.
    A mismatching readback cannot release the next write. On timeout, transport
    failure or reconnect, invalidate the state and require a fresh read.
    """

    def __init__(self):
        self.confirmed: int | None = None
        self.pending: int | None = None
        self._edits: dict[str, bool] = {}

    def observe(self, word: int) -> bool:
        """Accept a full device register; report whether pending write matched."""
        _validate_word(word)
        if self.pending is not None:
            if word != self.pending:
                return False
            self.pending = None
        self.confirmed = word
        return True

    def request(self, day: str, enabled: bool) -> None:
        """Queue the latest explicit intent for a day, not an encoded word."""
        if day not in WEEKDAYS or type(enabled) is not bool:
            raise ValueError("Invalid weekday change")
        if self.confirmed is None:
            raise ValueError("Read the NEXA weekday register before editing")
        # Validate against the intended state including outstanding changes.
        proposed = self.pending if self.pending is not None else self.confirmed
        edits = {**self._edits, day: enabled}
        # Apply enabling edits first; changing the sole active day may then
        # complete without passing through the forbidden zero-day mask.
        for value in (True, False):
            for name, state in edits.items():
                if state is value:
                    proposed = change_weekday(proposed, name, state)
        self._edits = edits

    def next_write(self) -> int | None:
        """Reserve the next word. Never issue it before the previous confirms."""
        if self.confirmed is None or self.pending is not None or not self._edits:
            return None
        proposed = self.confirmed
        for value in (True, False):
            for day, enabled in self._edits.items():
                if enabled is value:
                    proposed = change_weekday(proposed, day, enabled)
        self._edits.clear()
        if proposed == self.confirmed:
            return None
        self.pending = proposed
        return proposed

    def invalidate(self) -> None:
        """Drop stale confirmation and queued intents; do not replay writes."""
        self.confirmed = None
        self.pending = None
        self._edits.clear()
