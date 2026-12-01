"""Bounded observation of fresh non-retained telemetry on the new HA broker."""
import json
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from grobro.model.mqtt_config import subscription_rejected


def observe_live_telemetry(config, *, base_topic, serials, timeout=15):
    """Observe actual new state deliveries, not cached MQTT retained messages.

    This proves new broker traffic, not that every sensor in HA has updated.
    No extra polling or control commands are sent to the devices.
    """
    base = base_topic.rstrip("/")
    serials = set(serials)
    if not base or any(c in base for c in "+#\x00") or not serials or len(serials) > 1024:
        raise ValueError("Invalid telemetry scope")
    if any(not isinstance(s, str) or not s.isascii() or not s.isalnum() for s in serials):
        raise ValueError("Invalid device identity")
    topics = {f"{base}/grobro/{s}/state" for s in serials}
    ready, failed, complete = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()
    observed = set()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-telemetry-probe-" + uuid.uuid4().hex)
    if config.username:
        client.username_pw_set(config.username, config.password)
    config.configure_tls(client)

    def connected(c, userdata, flags, reason, properties):
        if getattr(reason, "is_failure", False) or reason != 0:
            failed.set()
            ready.set()
            return
        rc, _ = c.subscribe([(t, 1) for t in sorted(topics)])
        if rc != mqtt.MQTT_ERR_SUCCESS:
            failed.set()
            ready.set()

    def subscribed(c, userdata, mid, reasons, properties):
        if len(reasons) != len(topics) or subscription_rejected(reasons):
            failed.set()
        ready.set()

    def message(c, userdata, msg):
        if msg.retain or msg.topic not in topics or len(msg.payload) > 1024 * 1024:
            return
        try:
            values = json.loads(msg.payload)
        except (ValueError, UnicodeError, RecursionError):
            return
        if not isinstance(values, dict):
            return
        cached = values.get("battery_cached_values", {})
        if not isinstance(cached, dict):
            return
        # Require a current numeric measurement, not mere serial/status metadata.
        keys = {"out_power", "pv_tot_power", "tot_bat_soc_pct", "system_temp",
                "pv1_temp", "battery_stored_energy_kwh"}
        if not any(key in keys and key not in cached and type(value) in (int, float)
                   and __import__("math").isfinite(value) for key, value in values.items()):
            return
        with lock:
            observed.add(msg.topic)
            if observed == topics:
                complete.set()

    def disconnected(c, userdata, flags, reason, properties):
        failed.set()
        ready.set()
        complete.set()

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = message
    client.on_disconnect = disconnected
    deadline = time.monotonic() + timeout
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(max(0, deadline - time.monotonic())) or failed.is_set():
            return {"verified": False, "observed_count": 0, "expected_count": len(topics), "reason": "subscription_failed"}
        complete.wait(max(0, deadline - time.monotonic()))
        with lock:
            count = len(observed)
        verified = count == len(topics) and not failed.is_set()
        return {"verified": verified, "observed_count": count,
                "expected_count": len(topics), "reason": "live_observed" if verified else "live_incomplete"}
    finally:
        client.disconnect()
        client.loop_stop()
