"""Guarded restore of missing retained messages; not wired into runtime yet."""
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from grobro.broker.retain_backup import validate_backup
from grobro.broker.retain_snapshot import collect_retained


def restore_missing(config, backup, *, base_topic, known_serials, published_topics=(),
                    confirmed=False, isolated_endpoint_verified=False, timeout=15):
    """Restore only absent, validated topics on a verified quiescent broker.

    The caller must independently verify endpoint identity, that Core is not
    consuming the endpoint, and that no concurrent publishers can write these
    topics. MQTT has no compare-and-set or atomic retained snapshot. A quiet
    snapshot alone cannot establish these preconditions.
    """
    if confirmed is not True or isolated_endpoint_verified is not True:
        raise ValueError("Verified isolated endpoint and confirmation required")
    retained = validate_backup(backup, config, base_topic=base_topic,
                               known_serials=known_serials, published_topics=published_topics)
    current = collect_retained(config, retained, timeout=timeout)
    if not current.get("subscription_confirmed"):
        raise RuntimeError("Restore snapshot not confirmed")
    existing = current["retained"]
    if any(topic in existing and existing[topic] != payload for topic, payload in retained.items()):
        raise RuntimeError("Restore blocked by changed retained messages")
    missing = {topic: payload for topic, payload in retained.items() if topic not in existing}
    if not missing:
        return {"restored": [], "already_present": sorted(existing)}
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-retain-restore-" + uuid.uuid4().hex)
    if config.username:
        client.username_pw_set(config.username, config.password)
    config.configure_tls(client)
    ready = threading.Event()
    failed = threading.Event()

    def connected(c, userdata, flags, reason, properties):
        if getattr(reason, "is_failure", False) or reason != 0:
            failed.set()
        ready.set()

    def disconnected(c, userdata, flags, reason, properties):
        failed.set()
        ready.set()

    client.on_connect = connected
    client.on_disconnect = disconnected
    deadline = time.monotonic() + timeout
    restored = []
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(max(0, deadline - time.monotonic())) or failed.is_set():
            raise RuntimeError("Restore connection failed")
        for topic, payload in sorted(missing.items()):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or failed.is_set():
                raise RuntimeError("Restore interrupted; inspect broker before retry")
            info = client.publish(topic, payload, qos=1, retain=True)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("Restore publish rejected")
            info.wait_for_publish(timeout=remaining)
            if not info.is_published() or failed.is_set():
                raise RuntimeError("Restore acknowledgement missing; inspect broker before retry")
            restored.append(topic)
    finally:
        client.disconnect()
        client.loop_stop()
    verification = collect_retained(config, retained, timeout=timeout)
    if not verification.get("subscription_confirmed") or any(
        verification["retained"].get(topic) != payload for topic, payload in retained.items()
    ):
        raise RuntimeError("Restore readback incomplete; inspect broker before retry")
    return {"restored": restored, "already_present": sorted(existing)}
