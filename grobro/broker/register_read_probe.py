"""Read-only holding register route observation for migration diagnostics.

An observed response is evidence of fresh readback traffic, not proof of
causal correlation: the Growatt protocol has no per-request nonce here.
Unchanged values may be suppressed by the normal HA publishing path.
"""
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from grobro import model
from grobro.ha.supervisor_config import _supervisor_request
from grobro.model.mqtt_config import subscription_rejected


def observe_register_read(config, *, base_topic, device_id, register_name, timeout=10):
    base = base_topic.rstrip("/")
    if not base or any(ch in base for ch in "+#\x00"):
        raise ValueError("Invalid MQTT prefix")
    if not isinstance(device_id, str) or not device_id.isascii() or not device_id.isalnum():
        raise ValueError("Invalid device identity")
    if not isinstance(register_name, str) or not register_name.isascii() or not register_name.replace("_", "").isalnum() or register_name == "read_all":
        raise ValueError("Invalid single register name")
    known = model.get_known_registers(device_id)
    register = known.holding_registers.get(register_name) if known else None
    if register is None:
        raise ValueError("Unknown holding register")
    kind = register.homeassistant.type
    if kind not in {"number", "select", "switch", "time", "sensor", "button"}:
        raise ValueError("Unsupported readback type")
    command = f"{base}/button/grobro/{device_id}/{register_name}/read"
    response = f"{base}/{kind}/grobro/{device_id}/{register_name}/get"
    ready, failed, seen, armed = (threading.Event() for _ in range(4))
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-read-probe-" + uuid.uuid4().hex)
    if config.username:
        client.username_pw_set(config.username, config.password)
    config.configure_tls(client)

    def connected(c, userdata, flags, reason, properties):
        if getattr(reason, "is_failure", False) or reason != 0:
            failed.set()
            ready.set()
            return
        rc, _ = c.subscribe(response, qos=1)
        if rc != mqtt.MQTT_ERR_SUCCESS:
            failed.set()
            ready.set()

    def subscribed(c, userdata, mid, reasons, properties):
        if len(reasons) != 1 or subscription_rejected(reasons):
            failed.set()
        ready.set()

    def message(c, userdata, msg):
        if armed.is_set() and msg.topic == response and not msg.retain and msg.payload:
            seen.set()

    def disconnected(c, userdata, flags, reason, properties):
        failed.set()
        ready.set()
        seen.set()

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = message
    client.on_disconnect = disconnected
    deadline = time.monotonic() + timeout
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(max(0, deadline - time.monotonic())) or failed.is_set():
            return {"readback_observed": False, "commands_verified": False, "reason": "subscription_failed"}
        armed.set()
        _supervisor_request("POST", "/homeassistant/api/services/mqtt/publish",
                            {"topic": command, "payload": "READ", "retain": False, "qos": 1})
        observed = seen.wait(max(0, deadline - time.monotonic())) and not failed.is_set()
        return {"readback_observed": observed, "commands_verified": False,
                "reason": "readback_observed" if observed else "readback_not_observed"}
    finally:
        client.disconnect()
        client.loop_stop()
