"""Export limited diagnostic metadata; never include raw frames or log strings."""
from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timezone

_FAMILIES = {"noah", "nexa", "neo", "shinewelink", "spf", "min_xh2", "mod"}
_MEASUREMENTS = ("charging_discharging", "out_power", "pv_tot_power", "tot_bat_soc_pct",
                 "pv1_temp", "pv2_temp", "system_temp", "bat_soh", "battery_stored_energy_kwh",
                 "wifi_signal_strength", "last_activity_seconds")


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def build_support_bundle(inventory, cloud):
    counts = Counter()
    devices = []
    for item in inventory:
        family = item.get("family")
        family = family if isinstance(family, str) and family in _FAMILIES else "unknown"
        counts[family] += 1
        status = item.get("connection_status")
        entry = {
            "device": f"{family}-{counts[family]}",
            "family": family,
            "connection_status": status if status in ("online", "offline") else "unknown",
        }
        entry["measurements"] = {key: _number(item.get(key)) for key in _MEASUREMENTS
                                 if _number(item.get(key)) is not None}
        entry["batteries"] = [
            {key: _number(battery.get(key)) for key in ("slot", "soc", "temperature")
             if _number(battery.get(key)) is not None}
            for battery in item.get("batteries", [])[:4]
        ]
        devices.append(entry)
    cloud_status = cloud.get("status")
    return {
        "schema": 1,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "devices": devices,
        "cloud": {
            "enabled": cloud.get("enabled") is True,
            "status": cloud_status if cloud_status in ("disabled", "connected", "partial", "disconnected") else "unknown",
        },
    }
