"""In-process inventory of Growatt devices seen by Better GroBro."""

from __future__ import annotations

import threading
import time
from grobro.ha.battery_position import _serials_from_payload
from grobro.model.device_family import get_device_family

_LOCK = threading.Lock()
_DEVICES: dict[str, dict[str, object]] = {}


def observe_device(device_id: str) -> None:
    """Record one device that produced live telemetry."""
    device_id = str(device_id).strip()
    if not device_id:
        return

    with _LOCK:
        if device_id in _DEVICES:
            return

        family = get_device_family(device_id)
        _DEVICES[device_id] = {
            "device_id": device_id,
            "family": family.key if family else "unknown",
            "display_name": family.display_name if family else "UNKNOWN",
        }



def observe_device_activity(device_id: str) -> None:
    """Mirror an actual device activity event from HA's existing availability path."""
    observe_device(device_id)
    with _LOCK:
        item = _DEVICES.get(device_id)
        if item is not None:
            item["_last_activity_monotonic"] = time.monotonic()


def observe_device_availability(device_id: str, online: bool) -> None:
    """Mirror an accepted HA availability publish, without a separate timer."""
    device_id = str(device_id).strip()
    if not device_id:
        return
    observe_device(device_id)
    with _LOCK:
        item = _DEVICES.get(device_id)
        if item is not None:
            item["_availability"] = "online" if online else "offline"


def observe_device_offline(device_id: str) -> None:
    """Legacy entrypoint for a confirmed device-offline event."""
    observe_device_availability(device_id, False)


def mark_all_devices_offline() -> None:
    """Reflect a disconnected HA MQTT bridge without losing device inventory."""
    with _LOCK:
        for item in _DEVICES.values():
            item["_availability"] = "offline"


def observe_wifi_signal(device_id: str, value) -> None:
    """Store the latest Wi-Fi signal value from device configuration."""
    device_id = str(device_id).strip()
    if not device_id or value is None:
        return
    try:
        signal = int(str(value).strip())
    except (TypeError, ValueError):
        return
    # Register 76 is defined as dBm. Zero/positive values are placeholders or
    # invalid readbacks, not usable Wi-Fi signal measurements.
    if signal >= 0 or signal < -120:
        return

    with _LOCK:
        item = _DEVICES.get(device_id)
        if item is None:
            family = get_device_family(device_id)
            item = _DEVICES[device_id] = {
                "device_id": device_id,
                "family": family.key if family else "unknown",
                "display_name": family.display_name if family else "UNKNOWN",
            }
        item["wifi_signal_strength"] = signal
        item["wifi_signal"] = signal


def observe_telemetry(device_id: str, payload: dict, max_bat: int = 1) -> None:
    """Store the small live snapshot used by the Ingress overview."""
    device_id = str(device_id).strip()
    if not device_id:
        return

    observe_wifi_signal(device_id, payload.get("wifi_signal_strength"))
    family = get_device_family(device_id)
    is_nexa = family is not None and family.key == "nexa"
    serials = _serials_from_payload(payload) if not is_nexa else {}
    batteries = []
    for slot in range(1, max(1, min(4, int(max_bat))) + 1):
        soc = payload.get(f"battery{slot}Soc" if is_nexa else f"bat_{slot}_soc_pct")
        temp = payload.get(f"battery{slot}Temp" if is_nexa else f"bat{slot}_temp")
        battery = {"slot": slot}
        serial = payload.get(f"battery{slot}Serial") if is_nexa else serials.get(slot)
        if serial:
            battery["serial"] = serial
        if soc is not None:
            battery["soc"] = soc
        if temp is not None:
            battery["temperature"] = temp
        batteries.append(battery)

    with _LOCK:
        item = _DEVICES.get(device_id)
        if item is None:
            family = get_device_family(device_id)
            item = _DEVICES[device_id] = {
                "device_id": device_id,
                "family": family.key if family else "unknown",
                "display_name": family.display_name if family else "UNKNOWN",
            }
        item["batteries"] = batteries
        for key in (
            "bat_sysstate",
            "charging_discharging",
            "out_power",
            "pv_tot_power",
            "tot_bat_soc_pct",
            "pv1_temp",
            "pv2_temp",
            "system_temp",
            "bat_soh",
            "battery_stored_energy_kwh",
        ):
            value = payload.get(key)
            if value is not None:
                item[key] = value


def observe_battery_cache(device_id: str, payload: dict) -> None:
    """Project cached measurements into ingress without changing the live feed."""
    cached = payload.get("battery_cached_values") or {}
    with _LOCK:
        item = _DEVICES.get(device_id)
        if not item:
            return
        item["cached_values"] = cached
        batteries = item.get("batteries", [])
        for battery in batteries:
            slot = battery.get("slot")
            is_nexa = item.get("family") == "nexa"
            for field, inventory_field in (
                (f"battery{slot}Soc" if is_nexa else f"bat_{slot}_soc_pct", "soc"),
                (f"battery{slot}Temp" if is_nexa else f"bat{slot}_temp", "temperature"),
            ):
                if field in cached:
                    battery[inventory_field] = payload.get(field)
                    battery[inventory_field + "_cached_minutes"] = cached[field]["age_minutes"]
                else:
                    battery.pop(inventory_field + "_cached_minutes", None)


def get_device_inventory() -> list[dict[str, object]]:
    """Return a stable snapshot sorted by family/name and device id."""
    with _LOCK:
        snapshot = []
        for item in _DEVICES.values():
            copy = dict(item)
            # Mirror the same status used by Home Assistant device availability.
            copy["connection_status"] = copy.pop("_availability", "unknown")
            last = copy.pop("_last_activity_monotonic", None)
            copy["last_activity_seconds"] = (
                round(max(0.0, time.monotonic() - last)) if last is not None else None
            )
            if "batteries" in copy:
                copy["batteries"] = [dict(battery) for battery in copy["batteries"]]
            snapshot.append(copy)
    return sorted(
        snapshot,
        key=lambda item: (item["display_name"], item["device_id"]),
    )


def clear_device_inventory() -> None:
    """Test helper."""
    with _LOCK:
        _DEVICES.clear()
