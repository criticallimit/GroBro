"""Automatic Growatt clock synchronization for Home Assistant runtime."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from grobro.ha.timer_runtime import daemon_timer, effective_device_timeout, guard_runtime, runtime_lock
from grobro.model.device_family import get_device_type_name, is_family, supports_time_sync
from grobro.model.mqtt_config import publish_succeeded

LOG = logging.getLogger(__name__)
_TIME_SYNC_REGISTER = 31
_TIME_SYNC_HOURS = (0, 12)


def seconds_until_next_time_sync(now: datetime | None = None) -> float:
    current = now or datetime.now()
    candidates = []
    for hour in _TIME_SYNC_HOURS:
        candidate = current.replace(hour=hour, minute=0, second=0, microsecond=0)
        if candidate <= current:
            candidate += timedelta(days=1)
        candidates.append(candidate)
    return max(1.0, (min(candidates) - current).total_seconds())


def _sync_clock(client, device_id: str, now: datetime | None = None) -> bool:
    callback = getattr(client, "on_config_command", None)
    if not callable(callback) or not supports_time_sync(device_id):
        return False
    ready = getattr(client, "config_reads_ready", None)
    if callable(ready) and not ready():
        return False
    value = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    try:
        if not publish_succeeded(callback(device_id, _TIME_SYNC_REGISTER, value)):
            LOG.warning("%s %s: MQTT rejected automatic clock synchronization", get_device_type_name(device_id), device_id)
            return False
    except Exception as exc:
        LOG.warning("%s %s: automatic clock synchronization failed (%s)", get_device_type_name(device_id), device_id, exc)
        return False
    return True


@guard_runtime
def observe_clock_telemetry(client, device_id: str) -> None:
    """Sync a NEO on first live telemetry or after a genuine sleep gap."""
    if not is_family(device_id, "neo") or not supports_time_sync(device_id):
        return
    seen = getattr(client, "_clock_telemetry_seen", None)
    if seen is None:
        seen = client._clock_telemetry_seen = {}
    pending = getattr(client, "_clock_wake_pending", None)
    if pending is None:
        pending = client._clock_wake_pending = set()
    now = time.monotonic()
    previous = seen.get(device_id)
    seen[device_id] = now
    if previous is None or now - previous >= max(900, effective_device_timeout(client, device_id)):
        pending.add(device_id)
    if device_id in pending and _sync_clock(client, device_id):
        pending.discard(device_id)


@guard_runtime
def sync_supported_clocks(client, now: datetime | None = None) -> int:
    current = now or datetime.now()
    monotonic_now = time.monotonic()
    synced = 0
    for device_id in tuple(getattr(client, "_config_cache", {})):
        last_seen = getattr(client, "_device_last_seen", {}).get(device_id)
        if last_seen is None or not 0 <= monotonic_now - last_seen < effective_device_timeout(client, device_id):
            continue
        if _sync_clock(client, device_id, current):
            synced += 1
    if synced:
        LOG.info("Growatt device clocks synchronized (%s device(s))", synced)
    return synced


@guard_runtime
def schedule_next_time_sync(client) -> None:
    previous = getattr(client, "_time_sync_timer", None)
    if previous is not None:
        try:
            previous.cancel()
        except Exception:  # pragma: no cover
            pass

    def run_and_reschedule():
        with runtime_lock(client):
            if getattr(client, "_stopped", False) or client._time_sync_timer is not timer:
                return
            client._time_sync_timer = None
            sync_supported_clocks(client)
            schedule_next_time_sync(client)

    client._time_sync_timer = None
    try:
        timer = daemon_timer(seconds_until_next_time_sync(), run_and_reschedule)
        client._time_sync_timer = timer
        timer.start()
    except (RuntimeError, OSError) as exc:
        client._time_sync_timer = None
        LOG.warning("Could not schedule automatic clock synchronization (%s)", exc)
