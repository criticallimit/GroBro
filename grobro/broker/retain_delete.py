"""Guarded deletion of backed-up retained messages on a retired broker.

Not wired to the application or Ingress. The caller must independently verify
broker identity, completed migration, and isolation from Core's discovery path.
"""
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from grobro.broker.retain_backup import validate_backup
from grobro.broker.retain_snapshot import collect_retained


def delete_backed_up(config, backup, *, base_topic, known_serials, published_topics=(),
                     confirmed=False, isolated_endpoint_verified=False,
                     migration_verified=False, timeout=15):
    if not (confirmed is True and isolated_endpoint_verified is True and migration_verified is True):
        raise ValueError("Verified migration, isolated endpoint and confirmation required")
    retained = validate_backup(backup, config, base_topic=base_topic,
                               known_serials=known_serials, published_topics=published_topics)
    current = collect_retained(config, retained, timeout=timeout)
    if not current.get("subscription_confirmed"):
        raise RuntimeError("Cleanup snapshot not confirmed")
    existing = current["retained"]
    if any(topic in existing and existing[topic] != payload for topic, payload in retained.items()):
        raise RuntimeError("Cleanup blocked by changed retained messages")
    if not existing:
        return {"deleted": [], "not_observed": sorted(retained), "complete": False}

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="grobro-retain-cleanup-" + uuid.uuid4().hex)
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
    deleted = []
    try:
        client.connect_async(config.host, config.port, 20)
        client.loop_start()
        if not ready.wait(max(0, deadline - time.monotonic())) or failed.is_set():
            raise RuntimeError("Cleanup connection failed")
        for topic in sorted(existing):
            # MQTT offers no atomic conditional deletion. Quiescence and
            # identity must be established externally, not by this snapshot.
            remaining = deadline - time.monotonic()
            if remaining <= 0 or failed.is_set():
                raise RuntimeError("Cleanup interrupted; keep backup and inspect broker")
            info = client.publish(topic, b"", qos=1, retain=True)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("Cleanup publish rejected")
            info.wait_for_publish(timeout=remaining)
            if not info.is_published() or failed.is_set():
                raise RuntimeError("Cleanup acknowledgement missing; keep backup")
            deleted.append(topic)
    finally:
        client.disconnect()
        client.loop_stop()
    verification = collect_retained(config, retained, timeout=timeout)
    if not verification.get("subscription_confirmed") or verification["retained"]:
        raise RuntimeError("Cleanup readback failed; keep backup and inspect broker")
    return {"deleted": deleted, "not_observed": sorted(set(retained) - set(existing)),
            "complete": False}
