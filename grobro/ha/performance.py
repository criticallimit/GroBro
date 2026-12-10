"""Low-risk Home Assistant telemetry hot-path optimizations.

This module deliberately changes no entity, topic, register or control semantics.
It combines repeated passes over one already-decoded telemetry payload into one
pass, normalizes Home Assistant power sensors in watts to whole-watt values, and
suppresses byte-identical repeated state payloads per device.
"""

from __future__ import annotations

import math
from collections import OrderedDict

from grobro.ha import client as ha_client_module

_REGISTER_RULES_CACHE = OrderedDict()
_REGISTER_RULES_CACHE_LIMIT = 32
_BAT_SERIAL_GROUPS = (
    (2, ("bat2_ser_part_1", "bat2_ser_part_2", "bat2_ser_part_3", "bat2_ser_part_4"), "bat2_serial"),
    (3, ("bat3_ser_part_1", "bat3_ser_part_2", "bat3_ser_part_3", "bat3_ser_part_4"), "bat3_serial"),
    (4, ("bat4_ser_part_1", "bat4_ser_part_2", "bat4_ser_part_3", "bat4_ser_part_4"), "bat4_serial"),
)


def _register_rules(known_registers):
    """Cache static per-register HA rules for one immutable runtime register map."""
    if known_registers is None:
        return {}, frozenset(), frozenset(), False

    cache_key = id(known_registers)
    cached = _REGISTER_RULES_CACHE.get(cache_key)
    if cached is not None and cached[0] is known_registers:
        _REGISTER_RULES_CACHE.move_to_end(cache_key)
        return cached[1]

    enum_registers: dict = {}
    invalid_battery_temps: set[str] = set()
    whole_watt_power: set[str] = set()
    has_battery_serial_parts = False

    for name, reg in known_registers.input_registers.items():
        data = getattr(reg.growatt, "data", None)
        if data is not None and getattr(data, "data_type", None) == "ENUM":
            enum_registers[name] = reg
        ha_reg = reg.homeassistant
        if (
            getattr(ha_reg, "device_class", None) == "power"
            and getattr(ha_reg, "unit_of_measurement", None) == "W"
        ):
            whole_watt_power.add(name)
        if (name.startswith("bat") and name.endswith("_temp")) or name in (
            "pv1_temp", "pv2_temp", "system_temp",
            "battery1Temp", "battery2Temp", "battery3Temp", "battery4Temp",
        ):
            # A raw zero in Kelvin decodes to -273.1 °C (not real telemetry).
            invalid_battery_temps.add(name)
        if name.startswith("bat") and "_ser_part_" in name:
            has_battery_serial_parts = True

    rules = (
        enum_registers,
        frozenset(invalid_battery_temps),
        frozenset(whole_watt_power),
        has_battery_serial_parts,
    )
    _REGISTER_RULES_CACHE[cache_key] = (known_registers, rules)
    _REGISTER_RULES_CACHE.move_to_end(cache_key)
    while len(_REGISTER_RULES_CACHE) > _REGISTER_RULES_CACHE_LIMIT:
        _REGISTER_RULES_CACHE.popitem(last=False)
    return rules


def _prepare_payload(
    client,
    state,
    effective_max_bat: int,
    known_registers,
    rules=None,
):
    """Apply the existing HA value rules in one pass over the source payload."""
    if rules is None:
        rules = _register_rules(known_registers)
    (
        enum_registers,
        invalid_battery_temps,
        whole_watt_power,
        _,
    ) = rules

    get_bat_number = ha_client_module._get_bat_number
    map_enum_value = ha_client_module.map_enum_value
    payload: dict = {}

    for key, raw_value in state.payload.items():
        bat_num = get_bat_number(key)
        if bat_num is not None and bat_num > effective_max_bat:
            continue

        value = raw_value
        if (
            isinstance(value, (int, float))
            and value == -273.1
            and key in invalid_battery_temps
        ):
            value = None

        enum_reg = enum_registers.get(key)
        if enum_reg is not None:
            value = map_enum_value(enum_reg, value)

        if (
            key in whole_watt_power
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and (not isinstance(value, float) or math.isfinite(value))
        ):
            value = int(round(value))

        payload[key] = value

    return payload


def _state_publish_cache(client) -> dict[str, str]:
    cache = getattr(client, "_state_publish_cache", None)
    if cache is None:
        cache = {}
        client._state_publish_cache = cache
    return cache


def _payload_compare_cache(client) -> dict[str, dict]:
    """Return the prepared-payload cache used before JSON serialization."""
    cache = getattr(client, "_last_state_payload", None)
    if cache is None:
        cache = {}
        client._last_state_payload = cache
    return cache


def _should_serialize_state(client, device_id: str, payload: dict, *, commit: bool = True) -> bool:
    """Return False when the prepared payload is unchanged.

    Comparing dictionaries before JSON encoding avoids repeated serialization and
    temporary string allocations for the common unchanged-telemetry case.
    """
    cache = _payload_compare_cache(client)
    if cache.get(device_id) == payload:
        return False
    if commit:
        cache[device_id] = payload.copy()
    return True


def _should_publish_state(client, device_id: str, payload_json: str, *, commit: bool = True) -> bool:
    """Return True only when this device's HA state actually changed."""
    cache = _state_publish_cache(client)
    if cache.get(device_id) == payload_json:
        return False
    if commit:
        cache[device_id] = payload_json
    return True


def clear_device_publish_cache(client, device_id: str) -> None:
    """Republish the first live measurement after this device was offline."""
    for cache_name in ("_state_publish_cache", "_last_state_payload", "_smart_meter_state_cache"):
        cache = getattr(client, cache_name, None)
        if cache is not None:
            cache.pop(device_id, None)
    holding = getattr(client, "_last_holding_state", None)
    if holding is not None:
        for key in tuple(holding):
            if key[0] == device_id:
                holding.pop(key, None)


def _clear_state_publish_cache(client) -> None:
    cache = getattr(client, "_state_publish_cache", None)
    if cache is not None:
        cache.clear()

    payload_cache = getattr(client, "_last_state_payload", None)
    if payload_cache is not None:
        payload_cache.clear()

    holding_cache = getattr(client, "_last_holding_state", None)
    if holding_cache is not None:
        holding_cache.clear()


def _should_publish_holding_state(client, device_id: str, name: str, value, *, commit: bool = True) -> bool:
    """Return True only when one holding-register state actually changed."""
    cache = getattr(client, "_last_holding_state", None)
    if cache is None:
        cache = {}
        client._last_holding_state = cache
    key = (device_id, name)
    if key in cache and cache[key] == value:
        return False
    if commit:
        cache[key] = value
    return True


def install_ha_performance_hook() -> None:
    """Backward-compatible no-op; telemetry optimization runs directly in Client."""
    return None
