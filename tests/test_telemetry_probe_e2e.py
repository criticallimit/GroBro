"""Real MQTT integration tests for migration telemetry observation."""
import json
import os
import threading
import uuid

import paho.mqtt.publish as publish
import pytest

from grobro.broker.telemetry_probe import observe_live_telemetry
from grobro.model.mqtt_config import MQTTConfig


@pytest.mark.integration
@pytest.mark.parametrize("scenario,expected", [
    ("fresh", 2), ("retained", 0), ("cached", 0),
    ("foreign", 0), ("partial", 1), ("invalid", 0),
])
def test_live_telemetry(scenario, expected):
    host = os.getenv("E2E_MQTT_HOST")
    port = os.getenv("E2E_MQTT_TARGET_PORT")
    if not (host and port):
        pytest.skip("Dedicated MQTT test broker required")
    config = MQTTConfig(host=host, port=int(port))
    base = "telemetry-test/" + uuid.uuid4().hex
    topics = [f"{base}/grobro/{serial}/state" for serial in ("DEVICE1", "DEVICE2")]
    valid = json.dumps({"out_power": 42})
    stop = threading.Event()
    errors = []

    def send(topic, payload, retain=False):
        publish.single(topic, payload, qos=1, retain=retain, hostname=host, port=int(port))

    if scenario == "retained":
        for topic in topics:
            send(topic, valid, True)

    def producer():
        try:
            while not stop.wait(0.15):
                if scenario == "fresh":
                    for topic in topics:
                        send(topic, valid)
                elif scenario == "cached":
                    for topic in topics:
                        send(topic, json.dumps({"out_power": 42, "battery_cached_values": {"out_power": {}}}))
                elif scenario == "foreign":
                    send(f"{base}/grobro/FOREIGN/state", valid)
                elif scenario == "partial":
                    send(topics[0], valid)
                elif scenario == "invalid":
                    for topic in topics:
                        send(topic, '{"out_power":true}')
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=producer, daemon=True)
    worker.start()
    try:
        result = observe_live_telemetry(config, base_topic=base,
                                       serials=["DEVICE1", "DEVICE2"], timeout=2.5)
        assert result["expected_count"] == 2
        assert result["observed_count"] == expected
        assert result["verified"] is (expected == 2)
    finally:
        stop.set()
        worker.join(timeout=5)
        if scenario == "retained":
            for topic in topics:
                send(topic, b"", True)
    assert not worker.is_alive()
    assert not errors
