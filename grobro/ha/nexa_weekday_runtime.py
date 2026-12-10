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
        "initial_reads": 0, "last_initial_read": None,
        "published": {}, "base_topic": None,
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


def _publish_confirmed_days(client, device_id, slot, entry):
    word = entry["sequence"].confirmed
    base_topic = entry["base_topic"]
    if word is None or base_topic is None:
        return
    for day, enabled in decode_weekdays(word).items():
        state = "ON" if enabled else "OFF"
        if entry["published"].get(day) == state:
            continue
        topic = f"{base_topic}/switch/grobro/{device_id}/slot{slot}_{day}/get"
        try:
            result = client._client.publish(topic, state, retain=False)
        except Exception:
            LOG.warning("NEXA %s slot %s weekday state publish failed; will retry", device_id, slot)
            continue
        if publish_succeeded(result):
            entry["published"][day] = state


def initialize_weekdays_on_telemetry(client, device_id, *, max_slots):
    """Read each configured slot once per connection, with one bounded retry.

    Only live telemetry drives initialization. Confirmed slots are not polled.
    At most one startup read is sent per telemetry callback, and no new slot
    is queried while a previous initialization read is still outstanding.
    """
    if not is_family(device_id, "nexa") or not getattr(client, "_ha_mqtt_connected", False):
        return
    slots = range(1, min(max_slots, 9) + 1)
    # Retry only state publications that MQTT did not accept, never reads or writes.
    for slot in slots:
        entry = _entry(client, device_id, slot)
        _publish_confirmed_days(client, device_id, slot, entry)
    if not callable(client.config_reads_ready) or not client.config_reads_ready():
        return
    now = time.monotonic()
    for slot in slots:
        entry = _entry(client, device_id, slot)
        last = entry["last_initial_read"]
        if entry["sequence"].confirmed is None and last is not None and now - last < CONFIRM_TIMEOUT:
            return
    for slot in slots:
        entry = _entry(client, device_id, slot)
        if entry["sequence"].confirmed is not None or entry["initial_reads"] >= 2:
            continue
        entry["initial_reads"] += 1
        entry["last_initial_read"] = now
        if not _send(client, device_id, weekday_register(device_id, slot)):
            LOG.warning("NEXA %s slot %s initial weekday read rejected", device_id, slot)
        return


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
    entry["base_topic"] = base_topic
    _publish_confirmed_days(client, device_id, slot, entry)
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
