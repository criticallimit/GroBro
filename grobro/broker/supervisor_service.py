"""Explicit registration of an already running internal MQTT broker.

Never delete or replace another provider. Home Assistant's discovery flow
requires user confirmation and is separate from service registration.
"""
from grobro.ha.supervisor_config import _addon_info, _supervisor_request
from grobro.broker.auto import select_broker


def register_internal_service(*, confirmed=False, broker_ready=False, credentials=None):
    if confirmed is not True or broker_ready is not True:
        raise ValueError("Confirmation and running internal broker required")
    info = _addon_info()
    slug, host = info.get("slug"), info.get("hostname")
    if info["options"].get("HA_BROKER") != "builtin":
        raise ValueError("Internal HA broker not selected")
    if not isinstance(slug, str) or not slug or not isinstance(host, str) or not host or any(c.isspace() for c in host):
        raise ValueError("Add-on identity unavailable")
    username, password = credentials or ("", "")
    if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
        raise ValueError("Internal credentials unavailable")
    if (username, password) != (info["options"].get("HA_BROKER_USER"), info["options"].get("HA_BROKER_PASS")):
        raise ValueError("Running broker configuration does not match stored options")
    services = _supervisor_request("GET", "/services")
    entries = _supervisor_request("GET", "/homeassistant/api/config/config_entries/entry?domain=mqtt")
    decision = select_broker(services=services, mqtt_entries=entries, self_slug=slug)
    payload = {"host": host, "port": 1883, "username": username, "password": password,
               "ssl": False, "protocol": "3.1.1"}
    if decision.get("mode") == "builtin" and decision.get("reason") == "no_existing_mqtt":
        # Supervisor rejects registration if a different provider wins a race.
        _supervisor_request("POST", "/services/mqtt", payload)
    elif decision.get("reason") in {"registered_service", "existing_service_confirmation_required"}:
        existing = _supervisor_request("GET", "/services/mqtt")
        if not isinstance(existing, dict) or (existing.get("app") or existing.get("addon")) != slug:
            raise ValueError("Another MQTT provider is active")
    else:
        raise ValueError("Existing or uncertain MQTT environment")
    registered = _supervisor_request("GET", "/services/mqtt")
    if not isinstance(registered, dict) or (registered.get("app") or registered.get("addon")) != slug or any(
        registered.get(key) != value for key, value in payload.items()
    ):
        raise ValueError("Internal service registration not confirmed")
    # Never announce a new integration when any MQTT entry already exists.
    entries = _supervisor_request("GET", "/homeassistant/api/config/config_entries/entry?domain=mqtt")
    if not isinstance(entries, list) or any(not isinstance(e, dict) or e.get("domain") != "mqtt" for e in entries):
        raise ValueError("MQTT integration state unknown")
    if entries:
        return {"registered": True, "discovery_announced": False, "integration_present": True}
    result = _supervisor_request("POST", "/discovery", {
        "service": "mqtt", "config": {**payload, "addon": "Better GroBro"},
    })
    if not isinstance(result, dict) or not isinstance(result.get("uuid"), str) or not result["uuid"]:
        raise ValueError("Discovery announcement not confirmed")
    return {"registered": True, "discovery_announced": True, "integration_present": False}
