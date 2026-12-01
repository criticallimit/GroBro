"""Conservative AUTO broker selection, without mutating Home Assistant.

A registered Supervisor service is not proof that Core uses that broker.
An empty service list is not proof that there is no manually configured broker.
"""
from grobro.ha.supervisor_config import _supervisor_request, SupervisorConfigError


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
        services = _supervisor_request("GET", "/services")
        entries = _supervisor_request("GET", "/homeassistant/api/config/config_entries/entry?domain=mqtt")
    except SupervisorConfigError:
        return {"mode": "unchanged", "reason": "supervisor_unavailable"}
    return select_broker(services=services, mqtt_entries=entries, self_slug=self_slug)
