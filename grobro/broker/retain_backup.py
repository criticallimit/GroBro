"""Private, endpoint-bound backup of eligible retained MQTT messages.

Backups contain original payloads and must never be exposed via diagnostics.
No restore or deletion is performed by this module.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from grobro.broker.cleanup import preview_owned_topics
from grobro.broker.retain_snapshot import MAX_BYTES, MAX_TOPICS


def endpoint_identity(config):
    """Describe the configured endpoint without including credentials."""
    return {"host": config.host.strip().lower().rstrip("."), "port": config.port,
            "tls": config.use_tls, "tls_verify": config.tls_verify}


def save_backup(config, retained, *, base_topic, known_serials, published_topics=(), directory=None):
    """Store only eligible messages; caller must use an authenticated snapshot."""
    eligible = preview_owned_topics(retained, base_topic=base_topic,
                                    known_serials=known_serials, published_topics=published_topics)
    if len(eligible) > MAX_TOPICS or sum(len(retained[t]) for t in eligible) > MAX_BYTES:
        raise ValueError("Retained backup exceeds limits")
    if not eligible:
        return None
    root = Path(directory) if directory is not None else Path.cwd() / "broker_migration"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid migration backup directory")
    root.chmod(0o700)
    body = {"schema": 1, "endpoint": endpoint_identity(config), "base_topic": base_topic,
            "messages": [{"topic": topic,
                          "payload": base64.b64encode(retained[topic]).decode("ascii"),
                          "sha256": hashlib.sha256(retained[topic]).hexdigest()}
                         for topic in eligible]}
    path = root / ("retained-" + uuid.uuid4().hex + ".json")
    fd, temporary = tempfile.mkstemp(prefix=".retained-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(body, file, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        return path
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def matches_endpoint(backup, config):
    """Configuration equality only; does not prove remote broker identity."""
    return isinstance(backup, dict) and backup.get("schema") == 1 and backup.get("endpoint") == endpoint_identity(config)


def validate_backup(backup, config, *, base_topic, known_serials, published_topics=()):
    """Validate all records before producing a restore preview.

    Checksums detect corruption, not authenticity. The caller must independently
    establish that the backup is local and trusted, and verify broker identity
    before any future write. No MQTT publication happens here.
    """
    if not matches_endpoint(backup, config):
        raise ValueError("Backup endpoint does not match")
    if backup.get("base_topic") != base_topic:
        raise ValueError("Backup discovery prefix does not match")
    messages = backup.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_TOPICS:
        raise ValueError("Invalid backup message list")
    retained = {}
    total = 0
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("Invalid backup message")
        topic = message.get("topic")
        encoded = message.get("payload")
        checksum = message.get("sha256")
        if not isinstance(topic, str) or not topic or topic in retained:
            raise ValueError("Invalid or duplicate backup topic")
        if not isinstance(encoded, str) or len(encoded) > ((MAX_BYTES + 2) // 3) * 4:
            raise ValueError("Invalid backup payload")
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError):
            raise ValueError("Invalid backup payload encoding") from None
        if not payload or hashlib.sha256(payload).hexdigest() != checksum:
            raise ValueError("Backup checksum mismatch")
        total += len(payload)
        if total > MAX_BYTES:
            raise ValueError("Backup exceeds payload limit")
        retained[topic] = payload
    eligible = preview_owned_topics(retained, base_topic=base_topic,
                                    known_serials=known_serials, published_topics=published_topics)
    if set(eligible) != set(retained):
        raise ValueError("Backup contains unverified topics")
    return retained
