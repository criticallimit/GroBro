"""Opt-in source-only transition; never change the Home Assistant MQTT target."""
import os
from grobro.serials import required_device_allowlist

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
    required_device_allowlist(options.get("DEVICE_BROKER_ALLOW", ""))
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


def restore_external_device_broker(*, confirmed=False):
    """Restore the saved external source mode, not the datalogger endpoints.

    Allow recovery even if the internal listener has failed. The caller must
    restore affected datalogger endpoints separately before telemetry resumes.
    """
    if confirmed is not True:
        raise ValueError("Source rollback confirmation required")
    info = _addon_info()
    options = info["options"]
    status = snapshot()
    if options.get("DEVICE_BROKER") != "builtin" or status["source_mode"] != "builtin":
        raise ValueError("Internal source mode required")
    if options.get("HA_BROKER", "external") != status["target_mode"]:
        raise ValueError("Saved and running HA target modes must agree")
    host = options.get("SOURCE_MQTT_HOST", "homeassistant.local")
    port = options.get("SOURCE_MQTT_PORT", 7006)
    if not isinstance(host, str) or not host.strip() or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid saved external source endpoint")
    if _addon_info()["options"] != options:
        raise ValueError("Configuration changed during source rollback")
    saved = save_addon_options({"DEVICE_BROKER": "external"})
    if saved.get("DEVICE_BROKER") != "external":
        raise RuntimeError("Source mode not saved")
    return {"source_mode": "external", "target_mode": status["target_mode"],
            "restart_required": True, "device_endpoints_changed": False,
            "cleanup_allowed": False}
