"""Fail-closed migration planning; no real cloud writes enabled yet."""
import ipaddress

from grobro.cloud_setup.endpoint import LAN_NETWORKS


def plan_migration(device, current, broker):
    """Return an immutable-in-effect proposal, never issue a network command."""
    blocked = {"allowed": False, "operations": []}
    if device.get("known_locally") or device.get("status") != "candidate":
        return {**blocked, "reason": "not_new_supported_device"}
    if device.get("record_kind") == "inverter" or device.get("is_gateway"):
        return {**blocked, "reason": "logger_identity_requires_validation"}
    if device.get("family") not in {"noah", "nexa"} or not device.get("type_confirmed"):
        return {**blocked, "reason": "unverified_model"}
    if device.get("inverter_lookup_failed"):
        return {**blocked, "reason": "incomplete_inventory"}
    if not broker.get("ready"):
        return {**blocked, "reason": "broker_not_ready"}
    try:
        target = ipaddress.IPv4Address(broker["host"])
        port = broker["port"]
        if not any(target in net for net in LAN_NETWORKS) or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        return {**blocked, "reason": "invalid_destination"}
    if not isinstance(current, dict) or type(current.get("port")) is not int:
        return {**blocked, "reason": "readback_required"}
    host = current.get("host")
    if not isinstance(host, str):
        return {**blocked, "reason": "readback_required"}
    if host == str(target) and current["port"] == port:
        return {**blocked, "reason": "already_target"}
    if host.lower().rstrip(".") != "mqtt.growatt.com":
        return {**blocked, "reason": "existing_nonstandard_destination"}
    if current["port"] != port:
        return {**blocked, "reason": "non_atomic_port_change"}
    return {
        "allowed": False,  # No firmware-specific write validation yet.
        "reason": "live_validation_required",
        "operations": [{"register": 17, "value": str(target)}],
        "serial": device["serial"],
        "previous": {"host": host, "port": current["port"]},
        "target": {"host": str(target), "port": port},
    }
