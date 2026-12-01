"""Real MQTT 5 authentication, retained storage and lifecycle tests."""
import shutil
import socket
import threading
from contextlib import contextmanager

import paho.mqtt.client as mqtt
import pytest

from grobro.broker.ha_broker import managed_ha_broker


@pytest.fixture
def broker_settings(monkeypatch, tmp_path):
    if not shutil.which("mosquitto") or not shutil.which("mosquitto_passwd"):
        pytest.skip("Mosquitto engine unavailable")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HA_BROKER", "builtin")
    monkeypatch.setenv("HA_BROKER_USER", "grobro")
    monkeypatch.setenv("HA_BROKER_PASS", "test: password")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return port


@contextmanager
def connected_client(port, username="grobro", password="test: password"):
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
    connected = threading.Event()
    results = []
    def on_connect(client, userdata, flags, reason, properties):
        results.append(reason)
        connected.set()
    client.on_connect = on_connect
    if username is not None:
        client.username_pw_set(username, password)
    client.connect("127.0.0.1", port, 10)
    client.loop_start()
    try:
        assert connected.wait(5), "No MQTT CONNACK"
        yield client, results[0]
    finally:
        client.disconnect()
        client.loop_stop()


def test_authentication(broker_settings):
    port = broker_settings
    with managed_ha_broker(host="127.0.0.1", port=port):
        with connected_client(port) as (_, reason):
            assert not reason.is_failure
        with connected_client(port, password="wrong") as (_, reason):
            assert reason.is_failure
        with connected_client(port, username=None) as (_, reason):
            assert reason.is_failure


def test_retained_state_survives_restart(broker_settings):
    port = broker_settings
    topic = "homeassistant/sensor/grobro/test/state"
    with managed_ha_broker(host="127.0.0.1", port=port):
        with connected_client(port) as (client, reason):
            assert not reason.is_failure
            info = client.publish(topic, "42", qos=1, retain=True)
            info.wait_for_publish(timeout=5)
            assert info.is_published()
    with managed_ha_broker(host="127.0.0.1", port=port):
        with connected_client(port) as (client, reason):
            assert not reason.is_failure
            received = threading.Event()
            messages = []
            def on_message(client, userdata, message):
                messages.append((message.topic, message.payload, message.retain))
                received.set()
            client.on_message = on_message
            assert client.subscribe(topic, qos=1)[0] == mqtt.MQTT_ERR_SUCCESS
            assert received.wait(5), "Retained state missing after restart"
            assert messages == [(topic, b"42", True)]
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(("127.0.0.1", port)) != 0
