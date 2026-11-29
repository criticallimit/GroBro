"""Read a local HA power sensor via the existing Supervisor API.

Network requests run outside the MQTT/runtime lock. Polling a state must not
make an old measurement fresh: preserve the timestamp reported by HA.
"""
from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime
from threading import Event, Thread

LOG = logging.getLogger(__name__)
_ENTITY_ID = re.compile(r"sensor\.[a-z0-9_]+\Z")
_POLL_INTERVAL = 2.0
_MAX_AGE = 60.0


def valid_power_entity_id(value: str) -> bool:
    return isinstance(value, str) and len(value) <= 255 and _ENTITY_ID.fullmatch(value) is not None


def _power_unit(state):
    if not isinstance(state, dict):
        return None
    attrs = state.get("attributes")
    if not isinstance(attrs, dict) or attrs.get("device_class") not in (None, "", "power"):
        return None
    unit = attrs.get("unit_of_measurement")
    return unit if unit in ("W", "kW") else None


@dataclass(frozen=True)
class PowerReading:
    watts: float
    reported_at: float
    received: float


def parse_power_state(state, *, wall_now=None, monotonic_now=None) -> PowerReading | None:
    unit = _power_unit(state)
    if unit is None:
        return None
    raw = state.get("state")
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        return None
    try:
        watts = float(raw) * (1000 if unit == "kW" else 1)
        if not math.isfinite(watts) or abs(watts) > 65535:
            return None
        timestamp = state.get("last_reported") or state.get("last_updated")
        if not isinstance(timestamp, str):
            return None
        reported = datetime.fromisoformat(timestamp)
        if reported.tzinfo is None:
            return None
        reported_at = reported.timestamp()
        age = (time.time() if wall_now is None else wall_now) - reported_at
        if age < -1 or age >= _MAX_AGE:
            return None
        received = (time.monotonic() if monotonic_now is None else monotonic_now) - max(age, 0)
        return PowerReading(watts, reported_at, received)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def read_power_entity(entity_id: str) -> PowerReading | None:
    if not valid_power_entity_id(entity_id):
        return None
    from grobro.ha.supervisor_config import _supervisor_request

    state = _supervisor_request("GET", f"/homeassistant/api/states/{entity_id}")
    if not isinstance(state, dict) or state.get("entity_id") != entity_id:
        return None
    return parse_power_state(state)


def list_power_entities() -> list[dict]:
    """Expose only power-sensor IDs, friendly names and units to local Ingress."""
    from grobro.ha.supervisor_config import _supervisor_request

    states = _supervisor_request("GET", "/homeassistant/api/states")
    if not isinstance(states, list):
        return []
    result = []
    for state in states:
        unit = _power_unit(state)
        if unit is None:
            continue
        entity_id = state.get("entity_id")
        if not valid_power_entity_id(entity_id):
            continue
        name = state["attributes"].get("friendly_name")
        result.append({"entity_id": entity_id, "name": name[:200] if isinstance(name, str) else entity_id, "unit": unit})
    return sorted(result, key=lambda item: item["entity_id"])


class EntityMeterReader:
    """One bounded API request at a time; stop without joining under HA's lock."""

    def __init__(self, entity_id, callback):
        self.entity_id = entity_id
        self._callback = callback
        self._stop = Event()
        self._thread = Thread(target=self._run, name="grobro-entity-meter", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        failed = False
        while not self._stop.is_set():
            try:
                reading = read_power_entity(self.entity_id)
                failed = False
            except Exception:
                if not failed:
                    LOG.warning("External meter: Home Assistant state API unavailable")
                failed = True
                reading = None
            if self._stop.is_set():
                break
            self._callback(self, reading)
            if self._stop.wait(_POLL_INTERVAL):
                break
