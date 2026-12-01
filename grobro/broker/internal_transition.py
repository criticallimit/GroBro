"""Prepare and verify a local HA broker transition using server-owned options.

No Core configuration changes, restarts, retained deletions or device writes.
The separate manual HA integration reconfiguration is still required.
"""
import os
import secrets
from pathlib import Path

from grobro.broker.migration_runtime import prepare_migration, verify_migration_route, validate_prepared_transition, verify_migration_telemetry, preview_migration_cleanup, check_shared_mqtt_dependencies
from grobro.broker.ha_route_probe import verify_ha_publish_route
from grobro.broker.status import snapshot
from grobro.ha.device_inventory import get_device_inventory
from grobro.ha.supervisor_config import _addon_info, save_addon_options
from grobro.model.mqtt_config import MQTTConfig


def _configs(*, options=None):
    if options is None:
        options = _addon_info()["options"]
    old = MQTTConfig(host=options.get("TARGET_MQTT_HOST", "homeassistant.local"),
                     port=options.get("TARGET_MQTT_PORT", 1883),
                     use_tls=options.get("TARGET_MQTT_TLS", False),
                     tls_verify=options.get("TARGET_MQTT_TLS_VERIFY", False),
                     tls_ca_file=options.get("TARGET_MQTT_CA_FILE") or None,
                     username=options.get("TARGET_MQTT_USER") or None,
                     password=options.get("TARGET_MQTT_PASS") or None)
    if not old.host.strip() or not 1 <= old.port <= 65535:
        raise ValueError("Invalid old broker configuration")
    user, password = options.get("HA_BROKER_USER"), options.get("HA_BROKER_PASS")
    if not isinstance(user, str) or not isinstance(password, str) or not user or not password or ":" in user or any(c in user + password for c in "\r\n\x00"):
        raise ValueError("Configure internal broker credentials first")
    new = MQTTConfig(host="127.0.0.1", port=1883, username=user, password=password)
    return options, old, new


def prepare_internal_transition(*, confirmed=False, directory=None):
    if confirmed is not True:
        raise ValueError("Confirmation required")
    options = _addon_info()["options"]
    status = snapshot()
    if options.get("HA_BROKER", "external") != "external" or status["target_mode"] != "external" or not status["target_connected"]:
        raise ValueError("Active external HA broker required")
    # Generate only missing internal credentials; leave the active target unchanged.
    patch = {}
    if not options.get("HA_BROKER_USER"):
        patch["HA_BROKER_USER"] = "better-grobro"
    if not options.get("HA_BROKER_PASS"):
        patch["HA_BROKER_PASS"] = secrets.token_urlsafe(32)
    candidate = {**options, **patch}
    _, old, new = _configs(options=candidate)
    live = MQTTConfig.from_env("TARGET", MQTTConfig(host="homeassistant.local", port=1883))
    # Supervisor represents anonymous credentials as empty strings.
    live = live.model_copy(update={"username": live.username or None, "password": live.password or None})
    if live != old:
        raise ValueError("Saved external options differ from live connection")
    base_topic = options.get("HA_BASE_TOPIC", "homeassistant")
    if base_topic != os.getenv("HA_BASE_TOPIC", "homeassistant"):
        raise ValueError("Discovery prefix changed; restart before preparation")
    serials = {row["device_id"] for row in get_device_inventory()}
    serials.update(path.name[7:-5] for path in Path.cwd().glob("config_*.json"))
    if not serials or any(not isinstance(s, str) or not s.isascii() or not s.isalnum() for s in serials):
        raise ValueError("Verified device inventory required")
    if _addon_info()["options"] != options:
        raise ValueError("Broker configuration changed during preparation")
    if patch:
        save_addon_options(patch)
    return prepare_migration(old, new, base_topic=base_topic, known_serials=serials,
                             confirmed=True, directory=directory)


def verify_internal_transition(*, directory=None):
    options, old, new = _configs()
    status = snapshot()
    if options.get("HA_BROKER") != "builtin" or status["target_mode"] != "builtin" or not status["target_connected"]:
        raise ValueError("Active internal HA broker required")
    if (new.username, new.password) != (os.getenv("HA_BROKER_USER"), os.getenv("HA_BROKER_PASS")):
        raise ValueError("Saved internal credentials differ from live connection")
    return verify_migration_route(old, new, directory=directory)


def change_internal_transition(*, target, confirmed=False, directory=None):
    """Change only Better GroBro's HA target after a verified preparation.

    Core is never reconfigured here. Rollback requires the old broker to be
    reachable through Core again, to avoid silently disconnecting HA entities.
    No retained messages or registry entries are deleted.
    """
    if confirmed is not True or target not in {"builtin", "external"}:
        raise ValueError("Explicit broker transition confirmation required")
    options, old, new = _configs()
    current = options.get("HA_BROKER", "external")
    status = snapshot()
    if current == target or current not in {"external", "builtin"} or status["target_mode"] != current:
        raise ValueError("Saved and running broker modes must agree")
    base = options.get("HA_BASE_TOPIC", "homeassistant")
    if base != os.getenv("HA_BASE_TOPIC", "homeassistant"):
        raise ValueError("Discovery prefix changed")
    validate_prepared_transition(old, new, base_topic=base, directory=directory)
    if target == "builtin":
        if not status["target_connected"]:
            raise ValueError("Existing external broker must be connected")
        dependencies = check_shared_mqtt_dependencies(old, new, base_topic=base, directory=directory)
        if dependencies["shared_mqtt_detected"]:
            raise ValueError("Other MQTT entities detected; keep external HA target")
        # Confirm Core still reaches the old broker. The user must separately
        # reconfigure Core after startup of the internal broker.
        probe = verify_ha_publish_route(old)
    else:
        # A failed internal connection must not prevent recovery. However,
        # Core must be reachable on the old broker before stopping the new one.
        probe = verify_ha_publish_route(old)
    if probe.get("route_verified") is not True:
        raise ValueError("Original Home Assistant MQTT route not verified")
    if _addon_info()["options"] != options:
        raise ValueError("Broker configuration changed during transition")
    saved = save_addon_options({"HA_BROKER": target})
    if saved.get("HA_BROKER") != target:
        raise RuntimeError("Broker mode not saved")
    return {"mode": target, "restart_required": True,
            "ha_integration_reconfigured": False, "cleanup_allowed": False}


def verify_internal_telemetry(*, directory=None):
    options, old, new = _configs()
    status = snapshot()
    if options.get("HA_BROKER") != "builtin" or status["target_mode"] != "builtin" or not status["target_connected"]:
        raise ValueError("Active internal HA broker required")
    if (new.username, new.password) != (os.getenv("HA_BROKER_USER"), os.getenv("HA_BROKER_PASS")):
        raise ValueError("Saved internal credentials differ from live connection")
    base = options.get("HA_BASE_TOPIC", "homeassistant")
    if base != os.getenv("HA_BASE_TOPIC", "homeassistant"):
        raise ValueError("Discovery prefix changed")
    return verify_migration_telemetry(old, new, base_topic=base, directory=directory)


def preview_internal_cleanup(*, directory=None):
    """Read-only cleanup preview restricted to the currently active internal target."""
    options, old, new = _configs()
    status = snapshot()
    if options.get("HA_BROKER") != "builtin" or status["target_mode"] != "builtin" or not status["target_connected"]:
        raise ValueError("Active internal HA broker required")
    if (new.username, new.password) != (os.getenv("HA_BROKER_USER"), os.getenv("HA_BROKER_PASS")):
        raise ValueError("Saved internal credentials differ from live connection")
    base = options.get("HA_BASE_TOPIC", "homeassistant")
    if base != os.getenv("HA_BASE_TOPIC", "homeassistant"):
        raise ValueError("Discovery prefix changed")
    return preview_migration_cleanup(old, new, base_topic=base, directory=directory)


def switch_ha_broker(*, target, confirmed=False, directory=None):
    """Single explicit action for existing installations; retain all safety checks.

    The caller does not need to operate separate preparation buttons. HA Core
    must still be reconfigured explicitly; no other MQTT clients are migrated.
    """
    if confirmed is not True or target not in {"builtin", "external"}:
        raise ValueError("Explicit broker transition confirmation required")
    from grobro.broker.migration_runtime import migration_status
    current = snapshot()
    if current["target_mode"] == target:
        return {"mode": target, "restart_required": False, "cleanup_allowed": False}
    if target == "builtin" and migration_status(directory=directory)["stage"] == "idle":
        prepare_internal_transition(confirmed=True, directory=directory)
    return change_internal_transition(target=target, confirmed=True, directory=directory)
