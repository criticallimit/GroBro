"""Conservative AUTO broker selection, without mutating Home Assistant.

A registered Supervisor service is not proof that Core uses that broker.
An empty service list is not proof that there is no manually configured broker.
"""
import secrets
from pathlib import Path

from grobro.ha.supervisor_config import _supervisor_request, _addon_info, SupervisorConfigError, save_addon_options


def select_broker(*, services, mqtt_entries, manual_target=False, self_slug=None):
    """Pure decision; never change an existing connection or create an entry."""
    if manual_target:
        return {"mode": "external", "reason": "manual_target"}
    if not isinstance(services, dict) or not isinstance(services.get("services"), list):
        return {"mode": "unchanged", "reason": "service_status_unknown"}
    if not isinstance(mqtt_entries, list) or any(
        not isinstance(entry, dict) or entry.get("domain") != "mqtt"
        for entry in mqtt_entries
    ):
        return {"mode": "unchanged", "reason": "integration_status_unknown"}
    records = [item for item in services["services"]
               if isinstance(item, dict) and item.get("slug") == "mqtt"]
    if len(records) != 1 or type(records[0].get("available")) is not bool:
        return {"mode": "unchanged", "reason": "service_status_unknown"}
    service = records[0]
    if service["available"]:
        # With an existing Core entry the provider may differ from its current
        # broker. Do not silently select service credentials without validation.
        return {"mode": "external", "reason": "existing_service_confirmation_required"
                if mqtt_entries else "registered_service"}
    if mqtt_entries:
        return {"mode": "unchanged", "reason": "existing_integration_unknown_broker"}
    providers = service.get("providers")
    if not isinstance(providers, list) or any(not isinstance(p, str) for p in providers):
        return {"mode": "unchanged", "reason": "provider_status_unknown"}
    if any(provider != self_slug for provider in providers):
        return {"mode": "unchanged", "reason": "existing_provider_unavailable"}
    return {"mode": "builtin", "reason": "no_existing_mqtt"}


def inspect_environment(*, manual_target=False, self_slug=None):
    if manual_target:
        return select_broker(services=None, mqtt_entries=None, manual_target=True)
    try:
        if self_slug is None:
            self_slug = _addon_info().get("slug")
        services = _supervisor_request("GET", "/services")
        entries = _supervisor_request("GET", "/homeassistant/api/config/config_entries/entry?domain=mqtt")
    except SupervisorConfigError:
        return {"mode": "unchanged", "reason": "supervisor_unavailable"}
    return select_broker(services=services, mqtt_entries=entries, self_slug=self_slug)


def prepare_new_install_options(decision, current_options, service=None):
    """Prepare a credential-safe option patch for an explicitly confirmed setup.

    Never apply this to an existing installation without a separate migration.
    Credentials in the patch are for internal use only, not a browser response.
    """
    if not isinstance(current_options, dict) or not isinstance(decision, dict):
        raise ValueError("Invalid setup state")
    reason = decision.get("reason")
    if reason == "no_existing_mqtt" and decision.get("mode") == "builtin":
        user = current_options.get("HA_BROKER_USER") or "better-grobro"
        password = current_options.get("HA_BROKER_PASS") or secrets.token_urlsafe(32)
        if not isinstance(user, str) or not isinstance(password, str) or ":" in user or any(
            ch in user + password for ch in "\r\n\x00"
        ):
            raise ValueError("Invalid internal broker credentials")
        return {"HA_BROKER": "builtin", "HA_BROKER_USER": user, "HA_BROKER_PASS": password}
    if reason == "registered_service" and decision.get("mode") == "external":
        if not isinstance(service, dict):
            raise ValueError("Registered service details required")
        host, port = service.get("host"), service.get("port")
        tls = service.get("ssl", False)
        username, password = service.get("username", ""), service.get("password", "")
        if not isinstance(host, str) or not host.strip() or any(ch.isspace() for ch in host):
            raise ValueError("Invalid service host")
        if type(port) is not int or not 1 <= port <= 65535 or type(tls) is not bool:
            raise ValueError("Invalid service connection")
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError("Invalid service credentials")
        if service.get("protocol", "3.1.1") != "3.1.1":
            raise ValueError("Unsupported service MQTT protocol")
        return {"HA_BROKER": "external", "TARGET_MQTT_HOST": host,
                "TARGET_MQTT_PORT": port, "TARGET_MQTT_TLS": tls,
                "TARGET_MQTT_TLS_VERIFY": tls, "TARGET_MQTT_CA_FILE": "",
                "TARGET_MQTT_USER": username, "TARGET_MQTT_PASS": password}
    raise ValueError("Existing or uncertain installation requires manual migration")


def apply_new_install_recommendation(*, confirmed=False):
    """Apply a fresh recommendation only on an unused, default HA target.

    The caller must explicitly confirm a new installation. Never change the
    device source, overwrite custom target options, or touch MQTT retained data.
    Service registration and HA Core setup are deliberately separate steps.
    """
    if confirmed is not True:
        raise ValueError("New installation confirmation required")
    info = _addon_info()
    current = info["options"]
    if current.get("HA_BROKER", "external") != "external" or any(
        current.get(key) not in (None, "", default)
        for key, default in {
            "TARGET_MQTT_HOST": "homeassistant.local", "TARGET_MQTT_PORT": 1883,
            "TARGET_MQTT_USER": "", "TARGET_MQTT_PASS": "",
            "TARGET_MQTT_TLS": False, "TARGET_MQTT_TLS_VERIFY": False,
            "TARGET_MQTT_CA_FILE": "",
        }.items()
    ):
        raise ValueError("Existing target configuration must be preserved")
    if any(Path.cwd().glob("config_*.json")):
        raise ValueError("Existing device configuration requires migration")
    from grobro.ha.device_inventory import get_device_inventory
    if get_device_inventory():
        raise ValueError("Existing devices require migration")
    slug = info.get("slug")
    if not isinstance(slug, str) or not slug:
        raise ValueError("Add-on identity unavailable")
    decision = inspect_environment(self_slug=slug)
    service = None
    if decision.get("reason") == "registered_service":
        service = _supervisor_request("GET", "/services/mqtt")
        if not isinstance(service, dict) or not (service.get("app") or service.get("addon")):
            raise ValueError("Service provider identity unavailable")
        if (service.get("app") or service.get("addon")) == slug:
            raise ValueError("Existing internal service requires manual verification")
    changes = prepare_new_install_options(decision, current, service)
    # Recheck the HA environment before writing the add-on options.
    if inspect_environment(self_slug=slug) != decision or _addon_info()["options"] != current:
        raise ValueError("Broker configuration changed during setup")
    save_addon_options(changes)
    return {"mode": decision["mode"], "restart_required": True, "ha_integration_configured": False}


def onboarding_status():
    """Report a working existing target before asking Supervisor to discover one.

    Existing settings are never overwritten merely to adopt a recommendation.
    No credentials or raw Supervisor responses are returned to the browser.
    """
    from grobro.broker.status import snapshot
    from grobro.ha.device_inventory import get_device_inventory

    live = snapshot()
    if live.get("target_connected") is True:
        mode = live.get("target_mode")
        if mode in {"external", "builtin"}:
            return {"mode": mode, "reason": "existing_connection_active",
                    "can_apply": False, "can_register": mode == "builtin"}
    decision = inspect_environment()
    existing = bool(get_device_inventory()) or any(Path.cwd().glob("config_*.json"))
    return {**decision, "can_apply": not existing and decision["reason"] in
            {"no_existing_mqtt", "registered_service"}, "can_register": False}
