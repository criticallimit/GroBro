"""Exercise HA route comparison using two dedicated real MQTT brokers."""
import os

import paho.mqtt.publish as publish
import pytest

from grobro.broker.ha_route_probe import compare_ha_publish_routes
from grobro.model.mqtt_config import MQTTConfig


@pytest.mark.integration
@pytest.mark.parametrize("destinations,old_seen,new_seen,reason", [
    ("old", True, False, "old_route_observed"),
    ("new", False, True, "new_route_observed"),
    ("both", True, True, "both_routes_observed"),
    ("none", False, False, "challenge_missing"),
])
def test_compare_routes(monkeypatch, destinations, old_seen, new_seen, reason):
    host = os.getenv("E2E_MQTT_HOST")
    old_port = os.getenv("E2E_MQTT_PORT")
    new_port = os.getenv("E2E_MQTT_TARGET_PORT")
    if not (host and old_port and new_port):
        pytest.skip("Two dedicated integration test brokers required")
    assert old_port != new_port
    old = MQTTConfig(host=host, port=int(old_port))
    new = MQTTConfig(host=host, port=int(new_port))

    def service(method, path, payload):
        assert method == "POST"
        assert path == "/homeassistant/api/services/mqtt/publish"
        assert payload["retain"] is False
        assert payload["topic"].startswith("better-grobro/diagnostic/")
        for name, config in (("old", old), ("new", new)):
            if destinations in (name, "both"):
                publish.single(payload["topic"], payload["payload"], qos=1,
                               retain=False, hostname=config.host, port=config.port)
        return []

    monkeypatch.setattr("grobro.broker.ha_route_probe._supervisor_request", service)
    result = compare_ha_publish_routes(old, new, timeout=2)
    assert result["old_seen"] is old_seen
    assert result["new_seen"] is new_seen
    assert result["route_verified"] is (new_seen and not old_seen)
    assert result["reason"] == reason
    assert result["cleanup_allowed"] is False
