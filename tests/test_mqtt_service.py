"""Supervisor MQTT auto mode is opt-in and does not fall back to the device broker."""
import io
import json
from unittest.mock import patch

import pytest

from grobro.ha.mqtt_service import discover_mqtt_service
from grobro.model.mqtt_config import MQTTConfig


@pytest.mark.parametrize("wrapped", [True, False])
def test_supervisor_mqtt_service_config(wrapped, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")
    data = {"host": "core-mosquitto", "port": 1883, "ssl": False,
            "username": "service-user", "password": "service-pass"}
    response = {"result": "ok", "data": data} if wrapped else data
    with patch("grobro.ha.mqtt_service.urllib.request.urlopen",
               return_value=io.BytesIO(json.dumps(response).encode())) as opened:
        config = discover_mqtt_service()
    assert config == MQTTConfig(host="core-mosquitto", port=1883,
                                username="service-user", password="service-pass")
    request = opened.call_args.args[0]
    assert request.full_url == "http://supervisor/services/mqtt"
    assert request.get_header("Authorization") == "Bearer test-token"
    assert opened.call_args.kwargs["timeout"] == 5


@pytest.mark.parametrize("body", [
    {"result": "error", "message": "secret"},
    {"result": "ok", "data": None},
    {"host": "", "port": 1883},
    {"host": "broker", "port": True},
    {"host": "broker", "port": 70000},
    {"host": "broker", "ssl": "false"},
])
def test_invalid_service_response_is_rejected_without_leaking_details(body, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")
    with patch("grobro.ha.mqtt_service.urllib.request.urlopen",
               return_value=io.BytesIO(json.dumps(body).encode())):
        with pytest.raises(RuntimeError) as error:
            discover_mqtt_service()
    assert "secret" not in str(error.value)
    assert "test-token" not in str(error.value)


def test_service_tls_is_verified(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")
    response = {"host": "broker", "port": 8883, "ssl": True}
    with patch("grobro.ha.mqtt_service.urllib.request.urlopen",
               return_value=io.BytesIO(json.dumps(response).encode())):
        config = discover_mqtt_service()
    assert config.use_tls and config.tls_verify


def test_manual_target_does_not_contact_supervisor(monkeypatch):
    from grobro.ha_bridge import load_bridge_mqtt_configs

    monkeypatch.setenv("TARGET_MQTT_HOST", "manual.local")
    with patch("grobro.ha.mqtt_service.discover_mqtt_service") as discovery:
        _, target, _ = load_bridge_mqtt_configs()
    assert target.host == "manual.local"
    discovery.assert_not_called()


def test_explicit_auto_does_not_fall_back_to_source(monkeypatch):
    from grobro.ha_bridge import load_bridge_mqtt_configs

    monkeypatch.setenv("TARGET_MQTT_HOST", "auto")
    with patch("grobro.ha.mqtt_service.discover_mqtt_service",
               side_effect=RuntimeError("MQTT service unavailable")):
        with pytest.raises(RuntimeError, match="MQTT service unavailable"):
            load_bridge_mqtt_configs()
