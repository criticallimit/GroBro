"""Regression coverage for optional built-in broker modes."""
from unittest.mock import Mock, patch

import paho.mqtt.client as mqtt
import pytest

from grobro.broker import ha_broker
from grobro.broker.transport import BuiltinTransport


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setenv("DEVICE_BROKER_ALLOW", "DEVICE1234")
    monkeypatch.delenv("DEVICE_BROKER_PORT", raising=False)
    with patch("grobro.broker.transport.certificate_files", return_value=("cert", "key")), patch(
        "grobro.broker.transport.server_context"
    ), patch("grobro.broker.transport.DeviceBroker") as broker:
        instance = BuiltinTransport()
        yield instance, broker.return_value


def test_external_default(monkeypatch):
    monkeypatch.delenv("HA_BROKER", raising=False)
    assert not ha_broker.internal_enabled()
    with patch("grobro.broker.ha_broker.subprocess.Popen") as popen:
        with ha_broker.managed_ha_broker():
            pass
        popen.assert_not_called()


@pytest.mark.parametrize("user,password", [("", "secret"), ("user", ""), ("a:b", "secret"), ("user", "bad\npass")])
def test_internal_credentials_rejected(monkeypatch, user, password):
    monkeypatch.setenv("HA_BROKER_USER", user)
    monkeypatch.setenv("HA_BROKER_PASS", password)
    with pytest.raises(ValueError):
        ha_broker.internal_credentials()


def test_internal_credentials_preserve_password(monkeypatch):
    monkeypatch.setenv("HA_BROKER_USER", "grobro")
    monkeypatch.setenv("HA_BROKER_PASS", " password:with spaces ")
    assert ha_broker.internal_credentials() == ("grobro", " password:with spaces ")


def test_transport_readiness_and_shutdown(transport):
    instance, broker = transport
    instance.on_connect = Mock()
    instance.on_subscribe = Mock()
    instance.on_disconnect = Mock()
    assert not instance.is_connected()
    assert instance.subscribe("c/#")[0] == mqtt.MQTT_ERR_NO_CONN
    assert instance.loop_start() == mqtt.MQTT_ERR_SUCCESS
    assert instance.is_connected()
    broker.start.assert_called_once()
    instance.on_connect.assert_called_once_with(instance, None, None, 0, None)
    assert instance.subscribe("c/#")[0] == mqtt.MQTT_ERR_SUCCESS
    instance.on_subscribe.assert_called_once_with(instance, None, 1, [0], None)
    assert instance.subscribe("unsupported")[0] != mqtt.MQTT_ERR_SUCCESS
    instance.disconnect()
    instance.loop_stop()
    instance.on_disconnect.assert_called_once()
    broker.stop.assert_called_once()
    assert not instance.is_connected()


def test_offline_device_command_not_accepted(transport):
    instance, broker = transport
    instance.loop_start()
    broker.publish.return_value = False
    assert instance.publish("s/33/DEVICE1234", b"command")[0] == mqtt.MQTT_ERR_NO_CONN
    broker.publish.return_value = True
    assert instance.publish("s/33/DEVICE1234", b"command")[0] == mqtt.MQTT_ERR_SUCCESS
    broker.publish.assert_called_with("s/33/DEVICE1234", b"command")


def test_smart_meter_publish_propagates_target_result(transport):
    instance, broker = transport
    instance.loop_start()
    topic = "homeassistant/sensor/grobro/DEVICE1234/smart_meter/state"
    assert instance.publish(topic, "10")[0] == mqtt.MQTT_ERR_NO_CONN
    instance.external_publish = Mock(return_value=(mqtt.MQTT_ERR_NO_CONN, 0))
    assert instance.publish(topic, "10", qos=1, retain=True)[0] == mqtt.MQTT_ERR_NO_CONN
    instance.external_publish.assert_called_once_with(topic, "10", qos=1, retain=True, properties=None)
    broker.publish.assert_not_called()


def test_incoming_device_payload_preserved(transport):
    instance, _ = transport
    instance.on_message = Mock()
    instance._deliver("DEVICE1234", "c/33/DEVICE1234", b"raw")
    instance.on_message.assert_not_called()
    instance.loop_start()
    instance._deliver("DEVICE1234", "c/33/DEVICE1234", b"raw")
    _, _, message = instance.on_message.call_args.args
    assert message.topic == "c/33/DEVICE1234"
    assert message.payload == b"raw"
    assert message.properties is None


@pytest.mark.parametrize("value", ["", " ", "*", "ABC", "0PVP123456,#"])
def test_builtin_transport_requires_explicit_allowlist(monkeypatch, value):
    monkeypatch.setenv("DEVICE_BROKER_ALLOW", value)
    with patch("grobro.broker.transport.certificate_files") as cert:
        with pytest.raises(ValueError, match="allowlist"):
            BuiltinTransport()
        cert.assert_not_called()
