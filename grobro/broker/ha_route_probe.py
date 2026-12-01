"""Non-retained challenge verifies the HA MQTT publish route, not broker identity."""
import secrets
import threading
import uuid

import paho.mqtt.client as mqtt

from grobro.ha.supervisor_config import _supervisor_request
from grobro.model.mqtt_config import subscription_rejected


def verify_ha_publish_route(config, *, timeout=5):
    """Observe a fresh unique HA service message on the selected endpoint.

    A bridge may relay this message. Success alone cannot establish that Core
    is directly attached, that another broker is isolated, or that deletion is safe.
    """
    topic = "better-grobro/diagnostic/" + uuid.uuid4().hex
    challenge = secrets.token_hex(24)
    ready = threading.Event()
    seen = threading.Event()
    failed = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-ha-probe-" + uuid.uuid4().hex)
    if config.username:
        client.username_pw_set(config.username, config.password)
    config.configure_tls(client)

    def connected(c, userdata, flags, reason, properties):
        if getattr(reason, "is_failure", False) or reason != 0:
            failed.set()
            ready.set()
            return
        rc, _ = c.subscribe(topic, qos=1)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            failed.set()
            ready.set()

    def subscribed(c, userdata, mid, reasons, properties):
        if len(reasons) != 1 or subscription_rejected(reasons):
            failed.set()
        ready.set()

    def message(c, userdata, msg):
        if msg.topic == topic and not msg.retain and msg.payload == challenge.encode("ascii"):
            seen.set()

    def disconnected(c, userdata, flags, reason, properties):
        failed.set()
        ready.set()
        seen.set()

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = message
    client.on_disconnect = disconnected
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(timeout) or failed.is_set():
            return {"route_verified": False, "reason": "subscription_failed"}
        _supervisor_request("POST", "/homeassistant/api/services/mqtt/publish", {
            "topic": topic, "payload": challenge, "qos": 1, "retain": False,
        })
        verified = seen.wait(timeout) and not failed.is_set()
        return {"route_verified": verified, "reason": "challenge_received" if verified else "challenge_missing"}
    finally:
        client.disconnect()
        client.loop_stop()
