"""Exhaustive weekday mask regression checks without device writes."""
import pytest

from grobro.ha.nexa_weekdays import (
    WEEKDAYS, WeekdayWriteSequence, change_weekday, decode_weekdays, weekday_register,
)

NEXA = "0HVR0000TEST0001"


@pytest.mark.parametrize("slot", range(1, 10))
def test_weekday_register(slot):
    assert weekday_register(NEXA, slot) == 342 + 2 * (slot - 1)


def test_daily_slot_and_last_day_guard():
    assert all(decode_weekdays(0).values())
    assert change_weekday(0, "sunday", False) == 0x3F
    with pytest.raises(ValueError, match="final day"):
        change_weekday(1, "monday", False)


@pytest.mark.parametrize("upper", [0, 0x80, 0x100, 0x8000, 0xFF80])
def test_every_possible_weekday_mask_preserves_other_days_and_upper_bits(upper):
    for mask in range(128):
        word = upper | mask
        before = decode_weekdays(word)
        for day in WEEKDAYS:
            for enabled in (False, True):
                expected = {**before, day: enabled}
                if not any(expected.values()):
                    with pytest.raises(ValueError):
                        change_weekday(word, day, enabled)
                    continue
                updated = change_weekday(word, day, enabled)
                assert updated & ~0x7F == upper
                assert decode_weekdays(updated) == expected
                if before == expected:
                    assert updated == word


@pytest.mark.parametrize("slot", [0, 10, True, 1.5])
def test_invalid_slots_rejected(slot):
    with pytest.raises(ValueError):
        weekday_register(NEXA, slot)


@pytest.mark.parametrize("word", [-1, 65536, True, None, "3"])
def test_invalid_register_word_rejected(word):
    with pytest.raises(ValueError):
        decode_weekdays(word)


def test_other_device_families_rejected():
    with pytest.raises(ValueError):
        weekday_register("0PVP0000TEST0001", 1)


def test_quick_edits_wait_for_confirmation_and_keep_unknown_bits():
    sequence = WeekdayWriteSequence()
    sequence.observe(0x8001)
    sequence.request("tuesday", True)
    assert sequence.next_write() == 0x8003
    sequence.request("wednesday", True)
    sequence.request("monday", False)
    assert sequence.next_write() is None
    assert not sequence.observe(0x8001)  # delayed old response
    assert sequence.next_write() is None
    assert sequence.observe(0x8003)
    assert sequence.next_write() == 0x8006
    assert sequence.observe(0x8006)
    assert sequence.next_write() is None


def test_reconnect_discards_unconfirmed_and_queued_edits():
    sequence = WeekdayWriteSequence()
    sequence.observe(1)
    sequence.request("tuesday", True)
    assert sequence.next_write() == 3
    sequence.request("wednesday", True)
    sequence.invalidate()
    assert sequence.next_write() is None
    with pytest.raises(ValueError, match="before editing"):
        sequence.request("friday", True)
    sequence.observe(1)
    assert sequence.next_write() is None


def test_rejected_last_day_edit_does_not_change_queued_intents():
    sequence = WeekdayWriteSequence()
    sequence.observe(1)
    with pytest.raises(ValueError, match="final day"):
        sequence.request("monday", False)
    assert sequence.next_write() is None
    sequence.request("tuesday", True)
    sequence.request("monday", False)
    assert sequence.next_write() == 2


def test_noop_edit_does_not_produce_write():
    sequence = WeekdayWriteSequence()
    sequence.observe(0x8000)
    sequence.request("sunday", True)
    assert sequence.next_write() is None
    assert sequence.confirmed == 0x8000
