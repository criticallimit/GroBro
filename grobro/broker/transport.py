"""Optional device broker adapter for Better GroBro's Paho callback contract."""
import os
from dataclasses import dataclass

import paho.mqtt.client as mqtt

from grobro.serials import required_device_allowlist
from grobro.broker.certs import certificate_files
from grobro.broker.server import DeviceBroker, server_context


@dataclass
class DeviceMessage:
    topic: str
    payload: bytes
    qos: int = 0
    retain: bool = False
    properties: None = None


class BuiltinTransport:
    def __init__(self):
        allowed = required_device_allowlist(os.getenv("DEVICE_BROKER_ALLOW", ""))
        cert, key = certificate_files()
        self.broker = DeviceBroker(
            int(os.getenv("DEVICE_BROKER_PORT", "7006")),
            server_context(cert, key),
            on_message=self._deliver,
            allowed=allowed,
        )
        self.on_message = None
        self.on_connect = None
        self.on_connect_fail = None
        self.on_subscribe = None
        self.on_disconnect = None
        self.external_publish = None
        self._connected = False

    def is_connected(self):
        return self._connected

    def loop_start(self):
        self.broker.start()
        self._connected = True
        if self.on_connect:
            self.on_connect(self, None, None, 0, None)
        return mqtt.MQTT_ERR_SUCCESS

    def subscribe(self, topic, *args, **kwargs):
        if not self._connected:
            return mqtt.MQTT_ERR_NO_CONN, 0
        if topic != "c/#":
            return mqtt.MQTT_ERR_INVAL, 0
        if self.on_subscribe:
            self.on_subscribe(self, None, 1, [0], None)
        return mqtt.MQTT_ERR_SUCCESS, 1

    def disconnect(self):
        was_connected = self._connected
        self._connected = False
        if was_connected and self.on_disconnect:
            self.on_disconnect(self, None, None, 0, None)

    def loop_stop(self):
        self.disconnect()
        self.broker.stop()

    def publish(self, topic, payload=None, qos=0, retain=False, properties=None):
        if not self._connected:
            return mqtt.MQTT_ERR_NO_CONN, 0
        if topic.startswith("s/"):
            if not self.broker.publish(topic, bytes(payload or b"")):
                return mqtt.MQTT_ERR_NO_CONN, 0
            return mqtt.MQTT_ERR_SUCCESS, 0
        if self.external_publish is not None:
            return self.external_publish(topic, payload, qos=qos, retain=retain, properties=properties)
        return mqtt.MQTT_ERR_NO_CONN, 0

    def _deliver(self, serial, topic, payload):
        if self._connected and self.on_message:
            self.on_message(self, None, DeviceMessage(topic, payload))
