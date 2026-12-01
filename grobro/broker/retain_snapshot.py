"""Bounded read-only snapshot of exact Better GroBro MQTT topics."""
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from grobro.broker.cleanup import preview_owned_topics
from grobro.model.mqtt_config import subscription_rejected

MAX_TOPICS = 4096
MAX_BYTES = 8 * 1024 * 1024


def exact_topics(base_topic, known_serials, published_topics=()):
    base = base_topic.rstrip("/")
    if not base or any(c in base for c in "+#\x00"):
        raise ValueError("Invalid discovery prefix")
    known = {s for s in known_serials if isinstance(s, str) and s.isascii() and s.isalnum()}
    discovery = {f"{base}/device/{s}/config" for s in known}
    # Reuse the ownership namespace check for the trusted publish manifest.
    manifest = {t: b"" for t in published_topics if isinstance(t, str)}
    topics = discovery | set(preview_owned_topics(manifest, base_topic=base,
                                                   known_serials=known, published_topics=manifest))
    if len(topics) > MAX_TOPICS:
        raise ValueError("Too many retained topics to inspect")
    return sorted(topics)


def collect_retained(config, topics, *, timeout=10, settle=1):
    """Read only retained deliveries on exact subscriptions.

    MQTT has no retained enumeration completion marker. This bounded snapshot
    is explicitly best effort, never proof that every retained topic was read.
    No publications, including retained tombstones, are made.
    """
    topics = set(topics)
    if len(topics) > MAX_TOPICS or any(
        not isinstance(t, str) or not t or any(c in t for c in "+#\x00") for t in topics
    ):
        raise ValueError("Invalid exact topic list")
    if not topics:
        return {"retained": {}, "subscription_confirmed": True, "complete": False}
    lock = threading.Lock()
    ready = threading.Event()
    failed = threading.Event()
    retained = {}
    total = 0
    last = time.monotonic()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-retain-preview-" + uuid.uuid4().hex)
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
        nonlocal total, last
        if not msg.retain or msg.topic not in topics:
            return
        payload = bytes(msg.payload)
        with lock:
            size = total - len(retained.get(msg.topic, b"")) + len(payload)
            if size > MAX_BYTES:
                failed.set()
                ready.set()
                return
            retained[msg.topic] = payload
            total = size
            last = time.monotonic()

    def disconnected(c, userdata, flags, reason, properties):
        failed.set()
        ready.set()

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = message
    client.on_disconnect = disconnected
    deadline = time.monotonic() + timeout
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(max(0, deadline - time.monotonic())) or failed.is_set():
            raise RuntimeError("Retained snapshot subscription failed")
        start = time.monotonic()
        while time.monotonic() < deadline and not failed.is_set():
            with lock:
                quiet = time.monotonic() - max(start, last)
                if quiet >= settle:
                    break
            time.sleep(0.05)
        if failed.is_set():
            raise RuntimeError("Retained snapshot interrupted")
        with lock:
            return {"retained": dict(retained), "subscription_confirmed": True, "complete": False}
    finally:
        client.disconnect()
        client.loop_stop()
