"""Opt-in source-only transition; never change the Home Assistant MQTT target."""
import os

from grobro.broker.status import snapshot
from grobro.ha.supervisor_config import _addon_info, save_addon_options


def activate_device_broker(*, confirmed=False):
    """Enable the listener after its host port is explicitly mapped.

    The external broker is not stopped. Datalogger endpoints are not changed
    here. Until they are migrated, their telemetry may be interrupted.
    """
    if confirmed is not True:
        raise ValueError("Source transition confirmation required")
    info = _addon_info()
    options = info["options"]
    status = snapshot()
    if options.get("DEVICE_BROKER", "external") != "external" or status["source_mode"] != "external":
        raise ValueError("External source mode required")
    if options.get("HA_BROKER", "external") != status["target_mode"] or not status["target_connected"]:
        raise ValueError("Existing HA target must be connected")
    internal_port = int(os.getenv("DEVICE_BROKER_PORT", "7006"))
    mapping = info.get("network")
    port = mapping.get(f"{internal_port}/tcp") if isinstance(mapping, dict) else None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Publish a free device listener host port first")
    if bool(options.get("DEVICE_BROKER_CERT")) != bool(options.get("DEVICE_BROKER_KEY")):
        raise ValueError("Provide both certificate and key or neither")
    current = _addon_info()
    if current["options"] != options or current.get("network") != mapping:
        raise ValueError("Configuration changed during source preparation")
    saved = save_addon_options({"DEVICE_BROKER": "builtin"})
    if saved.get("DEVICE_BROKER") != "builtin":
        raise RuntimeError("Source mode not saved")
    return {"source_mode": "builtin", "target_mode": status["target_mode"],
            "restart_required": True, "device_endpoints_changed": False,
            "cleanup_allowed": False}
