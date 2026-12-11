"""Discover the Home Assistant MQTT service only when explicitly requested.

Adapted from Robert Zaage's GroBro v3.6.2 (grobro/addon.py).
The discovered credentials are used in memory and never logged or saved.
"""
import json
import os
import urllib.request

from grobro.model.mqtt_config import MQTTConfig


def discover_mqtt_service() -> MQTTConfig:
    token = os.getenv("SUPERVISOR_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Automatic target MQTT discovery requires Home Assistant Supervisor")
    request = urllib.request.Request(
        "http://supervisor/services/mqtt",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            body = json.load(response)
    except (OSError, ValueError):
        raise RuntimeError("Home Assistant MQTT service could not be discovered") from None
    if isinstance(body, dict) and "result" in body:
        if body.get("result") != "ok":
            raise RuntimeError("Home Assistant MQTT service is unavailable")
        body = body.get("data")
    if not isinstance(body, dict):
        raise RuntimeError("Invalid Home Assistant MQTT service response")
    host = body.get("host")
    port = body.get("port", 1883)
    tls = body.get("ssl", False)
    username = body.get("username")
    password = body.get("password")
    if (
        not isinstance(host, str) or not host.strip()
        or type(port) is not int or not 1 <= port <= 65535
        or type(tls) is not bool
        or (username is not None and not isinstance(username, str))
        or (password is not None and not isinstance(password, str))
    ):
        raise RuntimeError("Invalid Home Assistant MQTT service configuration")
    return MQTTConfig(
        host=host.strip(), port=port, use_tls=tls, tls_verify=tls,
        username=username or None, password=password or None,
    )
