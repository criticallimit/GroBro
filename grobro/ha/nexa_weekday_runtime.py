"""NEXA weekday controls using full words and confirmed readbacks."""
import logging
import time

from grobro.ha.nexa_weekdays import WEEKDAYS, WeekdayWriteSequence, decode_weekdays, weekday_register
from grobro.model.device_family import is_family
from grobro.model.modbus_function import GrowattModbusFunction, GrowattModbusFunctionSingle
from grobro.model.mqtt_config import publish_succeeded

LOG = logging.getLogger(__name__)
CONFIRM_TIMEOUT = 10.0
CONFIRMED_MAX_AGE = 120.0


def _entries(client):
    if not hasattr(client, "_nexa_weekday_entries"):
        client._nexa_weekday_entries = {}
    return client._nexa_weekday_entries


def invalidate_weekdays(client, device_id=None):
    entries = _entries(client)
    for key in tuple(entries):
        if device_id is None or key[0] == device_id:
            entries.pop(key, None)


def _entry(client, device_id, slot):
    return _entries(client).setdefault((device_id, slot), {
        "sequence": WeekdayWriteSequence(), "seen": None, "sent": None,
    })


def _send(client, device_id, register, value=None):
    if not callable(client.on_command) or not callable(client.config_reads_ready) or not client.config_reads_ready():
        return False
    return publish_succeeded(client.on_command(GrowattModbusFunctionSingle(
        device_id=device_id,
        function=(GrowattModbusFunction.READ_SINGLE_REGISTER if value is None
                  else GrowattModbusFunction.PRESET_SINGLE_REGISTER),
        register=register, value=register if value is None else value,
    )))


def _advance(client, device_id, slot, entry):
    sequence = entry["sequence"]
    value = sequence.next_write()
    if value is None:
        return
    register = weekday_register(device_id, slot)
    entry["sent"] = time.monotonic()
    try:
        if _send(client, device_id, register, value) and _send(client, device_id, register):
            return
    except Exception:
        sequence.invalidate()
        entry["sent"] = None
        raise
    sequence.invalidate()
    entry["sent"] = None
    LOG.warning("NEXA %s slot %s weekday write/readback rejected", device_id, slot)


def observe_weekday_word(client, device_id, name, word, *, base_topic, max_slots):
    """Consume only NEXA raw weekday holding register fields."""
    if not is_family(device_id, "nexa") or not name.startswith("slot") or not name.endswith("_weekdays_raw"):
        return False
    slot = int(name[4:-13])
    if not 1 <= slot <= min(max_slots, 9):
        return True
    entry = _entry(client, device_id, slot)
    sequence = entry["sequence"]
    now = time.monotonic()
    if entry["sent"] is not None and now - entry["sent"] >= CONFIRM_TIMEOUT:
        sequence.invalidate()
        entry["sent"] = None
    if not sequence.observe(word):
        return True
    entry["seen"] = now
    entry["sent"] = None
    for day, enabled in decode_weekdays(word).items():
        client._client.publish(
            f"{base_topic}/switch/grobro/{device_id}/slot{slot}_{day}/get",
            "ON" if enabled else "OFF", retain=False,
        )
    _advance(client, device_id, slot, entry)
    return True


def handle_weekday_command(client, device_id, name, raw, *, max_slots, retained=False):
    """Handle only dedicated NEXA weekday switches; never replay retained commands."""
    if not is_family(device_id, "nexa") or not name.startswith("slot"):
        return False
    prefix, _, day = name.partition("_")
    if day not in WEEKDAYS or not prefix[4:].isdigit():
        return False
    slot = int(prefix[4:])
    if retained or not 1 <= slot <= min(max_slots, 9):
        return True
    if raw not in ("ON", "OFF"):
        raise ValueError("Invalid NEXA weekday state")
    entry = _entry(client, device_id, slot)
    sequence = entry["sequence"]
    now = time.monotonic()
    if (
        entry["sent"] is not None and now - entry["sent"] >= CONFIRM_TIMEOUT
        or entry["seen"] is None
        or now - entry["seen"] >= CONFIRMED_MAX_AGE
    ):
        sequence.invalidate()
        entry["sent"] = None
    if sequence.confirmed is None:
        _send(client, device_id, weekday_register(device_id, slot))
        LOG.info("NEXA %s slot %s: read weekday word before editing", device_id, slot)
        return True
    sequence.request(day, raw == "ON")
    _advance(client, device_id, slot, entry)
    return True
