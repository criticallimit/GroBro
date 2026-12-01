"""Conservative AUTO broker selection, without mutating Home Assistant.

A registered Supervisor service is not proof that Core uses that broker.
An empty service list is not proof that there is no manually configured broker.
"""
import secrets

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
