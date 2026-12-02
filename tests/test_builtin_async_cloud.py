"""The optional built-in device broker must not wait for cloud DNS/TLS."""
from unittest.mock import Mock, patch

import paho.mqtt.client as mqtt
import pytest

from grobro.grobro.client import Client
from grobro.model.mqtt_config import MQTTConfig


@pytest.fixture
def source(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVICE_BROKER", "builtin")
    with patch("grobro.broker.transport.BuiltinTransport"):
        client = Client(MQTTConfig(host="unused", port=7006), MQTTConfig(host="cloud", port=7006))
    try:
        yield client
    finally:
        client.stop()


def cloud_client():
    client = Mock()
    client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
    client.subscribe.return_value = (mqtt.MQTT_ERR_SUCCESS, 1)
    client.publish.return_value = (mqtt.MQTT_ERR_SUCCESS, 1)
    client.is_connected.return_value = False
    return client


def test_async_cloud_connect_and_no_offline_replay(source):
    cloud = cloud_client()
    with patch("grobro.grobro.client.mqtt.Client", return_value=cloud):
        send = source._Client__publish_to_growatt_server
        send("QMNTEST", "c/33/QMNTEST", b"old", 1, False)
        cloud.connect.assert_not_called()
        cloud.connect_async.assert_called_once_with("cloud", 7006, 60)
        cloud.loop_start.assert_called_once()
        cloud.publish.assert_not_called()
        cloud.is_connected.return_value = True
        cloud.on_connect(cloud, None, None, 0, None)
        cloud.subscribe.assert_called_once_with("+/QMNTEST")
        send("QMNTEST", "c/33/QMNTEST", b"fresh", 1, False)
        cloud.publish.assert_called_once_with("c/33/QMNTEST", payload=b"fresh", qos=0, retain=False)
        cloud.is_connected.return_value = False
        cloud.on_disconnect(cloud, None, None, 1, None)
        send("QMNTEST", "c/33/QMNTEST", b"offline", 1, False)
        cloud.is_connected.return_value = True
        cloud.on_connect(cloud, None, None, 0, None)
        send("QMNTEST", "c/33/QMNTEST", b"new", 1, False)
        assert [c.kwargs["payload"] for c in cloud.publish.call_args_list] == [b"fresh", b"new"]
        assert cloud.subscribe.call_count == 2


def test_independent_cloud_clients(source):
    a, b = cloud_client(), cloud_client()
    b.is_connected.return_value = True
    with patch("grobro.grobro.client.mqtt.Client", side_effect=[a, b]):
        send = source._Client__publish_to_growatt_server
        send("QMNTEST1", "c/33/QMNTEST1", b"offline", 0, False)
        send("QMNTEST2", "c/33/QMNTEST2", b"live", 0, False)
        a.publish.assert_not_called()
        b.publish.assert_called_once_with("c/33/QMNTEST2", payload=b"live", qos=0, retain=False)
        a.connect.assert_not_called()
        b.connect.assert_not_called()
        assert len(source._forward_clients) == 2
