"""Exhaustive weekday mask regression checks without device writes."""
import pytest

from grobro.ha.nexa_weekdays import WEEKDAYS, change_weekday, decode_weekdays, weekday_register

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
