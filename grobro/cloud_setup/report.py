"""Allowlisted diagnostic report; no account, serials, addresses or raw replies."""
from grobro.cloud_setup.discovery import UPSTREAM_INVERTER_PREFIXES
from grobro.model.device_family import DEVICE_FAMILIES

MODELS = {family.display_name for family in DEVICE_FAMILIES} | set(UPSTREAM_INVERTER_PREFIXES.values())
FAMILIES = {family.key for family in DEVICE_FAMILIES}
STATUSES = {"already_known", "candidate", "upstream_only", "inverter_only", "unsupported"}
REASONS = {"not_new_supported_device", "logger_identity_requires_validation", "unverified_model",
           "incomplete_inventory", "broker_not_ready", "invalid_destination", "readback_required",
           "already_target", "existing_nonstandard_destination", "non_atomic_port_change",
           "live_validation_required"}
BROKER_REASONS = {"external_broker", "broker_not_ready", "port_mapping_unknown", "port_not_published",
                  "address_selection_required", "no_lan_address", "confirmation_required", "supervisor_unavailable"}


def _choice(value, choices):
    return value if isinstance(value, str) and value in choices else "unknown"


def _port(value):
    return value if type(value) is int and 1 <= value <= 65535 else None


def build_report(devices, broker, *, read_endpoints=False):
    """Use only known enum values and booleans; never copy arbitrary server text."""
    rows = []
    for device in devices:
        endpoint = device.get("endpoint") or {}
        host = endpoint.get("host")
        rows.append({
            "model": _choice(device.get("display_name"), MODELS),
            "family": _choice(device.get("family"), FAMILIES),
            "status": _choice(device.get("status"), STATUSES),
            "logger_linked_inverters": len(device.get("inverters", [])),
            "inverter_models": [_choice(name, MODELS) for name in device.get("inverter_models", [])],
            "type_confirmed": device.get("type_confirmed") is True,
            "inverter_lookup_failed": device.get("inverter_lookup_failed") is True,
            "endpoint_read": bool(endpoint),
            "endpoint_read_failed": device.get("endpoint_error") == "read_failed",
            "host_is_growatt": isinstance(host, str) and host.lower().rstrip(".") == "mqtt.growatt.com",
            "port": _port(endpoint.get("port")),
            "migration_reason": _choice((device.get("migration") or {}).get("reason"), REASONS),
        })
    return {
        "schema": 1, "discovery_success": True, "read_endpoints_requested": bool(read_endpoints),
        "devices": rows,
        "broker": {"ready": broker.get("ready") is True, "port": _port(broker.get("port")),
                   "reason": _choice(broker.get("reason"), BROKER_REASONS)},
        "writes_performed": False,
    }
