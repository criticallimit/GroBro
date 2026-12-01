"""Read-only comparison of authorized cloud loggers with local inventory."""
from pathlib import Path

from grobro.cloud_setup.portal import PortalError, portal_session
from grobro.ha.battery_position import load_battery_ui_state
from grobro.ha.device_inventory import get_device_inventory
from grobro.model.device_family import get_device_family


# Read-only identification snapshot from original GroBro 3.4.0
# https://github.com/robertzaage/GroBro/blob/c0a003825f19b5622591e9a9e33ecf9f82c8e657/grobro/model/growatt_registers.py
# These are INVERTER serial prefixes, not necessarily MQTT datalogger serials.
UPSTREAM_INVERTER_PREFIXES = {
    prefix: name
    for name, prefixes in (
        ("MIN TL-XH", ("ABJ", "SKL", "XVM", "SMN", "JGQ", "HJU", "VFJ")),
        ("MIN TL-X", ("QYL", "XTD", "BDK", "DCF", "WVN")),
        ("MIC TL-X", ("FPH", "FWJ")),
        ("MOD TL3-XH", ("XHL", "MFK", "PYL", "JCM", "MEK", "DFK", "FMP", "FPP", "FQP", "CZM")),
        ("MOD TL3-HU", ("DPS", "DMS", "DKS", "DO1", "TTS", "TSS", "EGR")),
        ("MID TL3-XH", ("KLN", "KMN", "KNN", "RKM", "DLP")),
        ("MID TL3-XL", ("GXF",)),
        ("MAX TL3", ("NAH",)),
        ("WIT", ("0PE", "0PC", "0PH", "0HU")),
        ("SPH", ("YRP", "DIE", "PYH", "NLC", "NRC")),
        ("SPA", ("WPD",)),
    )
    for prefix in prefixes
}


def known_local_serials():
    """Include sleeping and previously configured devices, not just live telemetry."""
    serials = {
        str(item["device_id"]).upper()
        for item in get_device_inventory()
        if item.get("device_id")
    }
    serials.update(
        str(item["device_id"]).upper()
        for item in load_battery_ui_state().get("devices", [])
        if item.get("device_id")
    )
    for prefix in ("config_", "gateway_"):
        for file in Path.cwd().glob(f"{prefix}*.json"):
            serial = file.stem.removeprefix(prefix)
            if get_device_family(serial.upper()) or serial.upper()[:3] in UPSTREAM_INVERTER_PREFIXES:
                serials.add(serial.upper())
    return serials


def classify_inverter(inverter, known):
    serial = inverter["serial"].upper()
    family = get_device_family(serial)
    upstream = UPSTREAM_INVERTER_PREFIXES.get(serial[:3])
    return {
        **inverter,
        "display_name": upstream or (family.display_name if family else "UNKNOWN"),
        "family": family.key if family else "unknown",
        "upstream_recognized": upstream is not None,
        "known_locally": serial in known,
        "write_enabled": False,
    }


def classify_devices(devices, local_serials):
    known = {serial.upper() for serial in local_serials}
    result = []
    for device in devices:
        serial = device["serial"].upper()
        family = get_device_family(serial)
        upstream_name = UPSTREAM_INVERTER_PREFIXES.get(serial[:3])
        inverter_only = device.get("record_kind") == "inverter"
        children = [classify_inverter(item, known) for item in device.get("inverters", [])]
        # An existing inverter behind a logger protects the whole logger from
        # migration. A generic logger's prefix alone cannot establish its model.
        already_known = serial in known or any(item["known_locally"] for item in children)
        models = sorted({item["display_name"] for item in children if item["display_name"] != "UNKNOWN"})
        supported = family is not None
        reported_type = str(device.get("device_type", "")).strip()
        type_confirmed = bool(family and reported_type == {"noah": "61", "nexa": "72"}.get(family.key))
        if already_known:
            status = "already_known"
        elif inverter_only:
            status = "inverter_only"
        elif supported:
            status = "candidate"
        elif upstream_name or any(item["upstream_recognized"] for item in children):
            status = "upstream_only"
        else:
            status = "unsupported"
        result.append({
            **device,
            "family": family.key if family else "unknown",
            "display_name": family.display_name if family else upstream_name or "UNKNOWN",
            "inverters": children,
            "inverter_models": models,
            "upstream_recognized": upstream_name is not None or any(item["upstream_recognized"] for item in children),
            "upstream_inverter_family": upstream_name,
            "is_gateway": bool(family and family.is_gateway) or bool(children and any(item["serial"].upper() != serial for item in children)),
            "known_locally": already_known,
            "supported_family": supported,
            "type_confirmed": type_confirmed,
            "status": status,
            "write_enabled": False,
        })
    return sorted(result, key=lambda item: (item["status"] != "candidate", item["serial"]))


def discover_account(username, password, *, read_endpoints=False):
    """Discover only devices associated with this authenticated account.

    Endpoint reading is explicit and limited to new supported devices. An
    individual failed read must not hide the rest of the account inventory.
    """
    with portal_session(username, password) as portal:
        devices = classify_devices(portal.list_devices(), known_local_serials())
        for device in devices:
            if read_endpoints and device["status"] == "candidate":
                try:
                    device["endpoint"] = portal.read_endpoint(device["serial"])
                except PortalError:
                    device["endpoint_error"] = "read_failed"
        return devices
