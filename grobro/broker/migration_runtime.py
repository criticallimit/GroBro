"""Persistent migration preparation and route verification, never destructive.

A saved journal is a progress record, not authorization for deletion.
Credentials are not written to the journal. Runtime checks are repeated.
"""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from grobro.broker.entity_continuity import capture_entities, compare_entities
from grobro.ha.registry_reader import read_entity_registry, read_entity_states
from grobro.broker.ha_route_probe import compare_ha_publish_routes
from grobro.broker.telemetry_probe import observe_live_telemetry
from grobro.broker.register_read_probe import observe_device_reads
from grobro.broker.retain_backup import endpoint_identity, save_backup, validate_backup
from grobro.broker.retain_snapshot import collect_retained, exact_topics

_LOCK = threading.RLock()
_MAX_JOURNAL = 512 * 1024
_MAX_BACKUP = 16 * 1024 * 1024


def _root(directory):
    root = Path(directory) if directory is not None else Path.cwd() / "broker_migration"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid migration directory")
    root.chmod(0o700)
    return root


def _read(path, limit):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Invalid migration file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Migration file too large")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Invalid migration record")
    return result


def _write(root, journal):
    fd, temporary = tempfile.mkstemp(prefix=".migration-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(journal, file, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, root / "pending.json")
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare_migration(old_config, new_config, *, base_topic, known_serials,
                      published_topics=(), confirmed=False, directory=None):
    """Prepare a backup of observed owned topics before changing settings."""
    if confirmed is not True:
        raise ValueError("Migration preparation requires confirmation")
    old, new = endpoint_identity(old_config), endpoint_identity(new_config)
    if (old["host"], old["port"]) == (new["host"], new["port"]):
        raise ValueError("HA target unchanged; keep existing discovery topics")
    with _LOCK:
        root = _root(directory)
        if (root / "pending.json").exists():
            raise ValueError("Migration already pending")
        serials = sorted(set(known_serials))
        manifest = sorted(set(published_topics))
        topics = exact_topics(base_topic, serials, manifest)
        snapshot = collect_retained(old_config, topics)
        if snapshot.get("subscription_confirmed") is not True:
            raise RuntimeError("Retained snapshot not confirmed")
        backup = save_backup(old_config, snapshot["retained"], base_topic=base_topic,
                             known_serials=serials, published_topics=manifest, directory=root)
        if backup is None:
            raise ValueError("No verified retained entries found; no cleanup prepared")
        retained = validate_backup(_read(backup, _MAX_BACKUP), old_config,
                                   base_topic=base_topic, known_serials=serials,
                                   published_topics=manifest)
        expected = set()
        for serial in serials:
            topic = f"{base_topic.rstrip('/')}/device/{serial}/config"
            if topic in retained:
                expected.update(json.loads(retained[topic])["cmps"])
        if not expected:
            raise ValueError("No verified discovery entities available")
        before = capture_entities(read_entity_registry(), expected)
        journal = {"schema": 1, "entities_before": before, "id": uuid.uuid4().hex, "stage": "prepared",
                   "old": old, "new": new, "base_topic": base_topic,
                   "serials": serials, "manifest": manifest, "backup": backup.name,
                   "observed_count": len(retained), "created": int(time.time())}
        _write(root, journal)
        return migration_status(directory=root)


def migration_status(*, directory=None):
    """Return sanitized progress without addresses, payloads or credentials."""
    with _LOCK:
        root = _root(directory)
        path = root / "pending.json"
        if not path.exists():
            return {"stage": "idle", "cleanup_allowed": False}
        journal = _read(path, _MAX_JOURNAL)
        if journal.get("schema") != 1 or journal.get("stage") not in {"prepared", "route_observed"}:
            raise ValueError("Unknown migration journal")
        return {"stage": journal["stage"], "observed_count": journal["observed_count"],
                "route_observed": journal.get("route_observed") is True,
                "entity_count": len(journal.get("entities_before", {})),
                "entity_check": journal.get("entity_check"),
                "telemetry_check": journal.get("telemetry_check"),
                "readback_check": journal.get("readback_check"),
                "cleanup_preview": journal.get("cleanup_preview"),
                "cleanup_allowed": False}


def verify_migration_route(old_config, new_config, *, directory=None):
    """Repeat live checks using the exact endpoints recorded before migration."""
    with _LOCK:
        root = _root(directory)
        journal = _read(root / "pending.json", _MAX_JOURNAL)
        if journal.get("schema") != 1 or journal.get("stage") not in {"prepared", "route_observed"}:
            raise ValueError("Unknown migration journal")
        if journal["old"] != endpoint_identity(old_config) or journal["new"] != endpoint_identity(new_config):
            raise ValueError("Migration endpoints changed")
        name = journal["backup"]
        if not isinstance(name, str) or Path(name).name != name or not name.startswith("retained-") or not name.endswith(".json"):
            raise ValueError("Invalid backup reference")
        validate_backup(_read(root / name, _MAX_BACKUP), old_config,
                        base_topic=journal["base_topic"], known_serials=journal["serials"],
                        published_topics=journal["manifest"])
        journal["stage"] = "prepared"
        journal["route_observed"] = False
        journal.pop("entity_check", None)
        journal.pop("telemetry_check", None)
        journal.pop("readback_check", None)
        journal.pop("cleanup_preview", None)
        _write(root, journal)
        result = compare_ha_publish_routes(old_config, new_config)
        if result.get("route_verified") is True:
            journal["stage"] = "route_observed"
            journal["route_observed"] = True
            _write(root, journal)
            before = journal.get("entities_before")
            if before:
                journal["entity_check"] = compare_entities(before, read_entity_registry(), read_entity_states())
                _write(root, journal)
        return {**migration_status(directory=root), "reason": result.get("reason")}


def validate_prepared_transition(old_config, new_config, *, base_topic, directory=None):
    """Check the persisted backup and identities before changing target mode."""
    with _LOCK:
        root = _root(directory)
        journal = _read(root / "pending.json", _MAX_JOURNAL)
        if journal.get("schema") != 1 or journal.get("stage") not in {"prepared", "route_observed"}:
            raise ValueError("Migration not prepared")
        if journal["old"] != endpoint_identity(old_config) or journal["new"] != endpoint_identity(new_config):
            raise ValueError("Migration endpoints changed")
        if journal.get("base_topic") != base_topic or not journal.get("entities_before"):
            raise ValueError("Migration discovery identity changed")
        name = journal["backup"]
        if not isinstance(name, str) or Path(name).name != name or not name.startswith("retained-") or not name.endswith(".json"):
            raise ValueError("Invalid backup reference")
        retained = validate_backup(_read(root / name, _MAX_BACKUP), old_config,
                                   base_topic=base_topic, known_serials=journal["serials"],
                                   published_topics=journal["manifest"])
        if len(retained) != journal["observed_count"]:
            raise ValueError("Backup count changed")
        return {"prepared": True, "cleanup_allowed": False}


def verify_migration_telemetry(old_config, new_config, *, base_topic, directory=None):
    """Observe new device traffic only after repeating route and entity checks."""
    with _LOCK:
        root = _root(directory)
        validate_prepared_transition(old_config, new_config, base_topic=base_topic, directory=root)
        status = verify_migration_route(old_config, new_config, directory=root)
        entities = status.get("entity_check") or {}
        if status["stage"] != "route_observed" or entities.get("identity_preserved") is not True:
            return {**status, "reason": "route_or_entity_identity_unverified"}
        journal = _read(root / "pending.json", _MAX_JOURNAL)
        evidence = observe_live_telemetry(new_config, base_topic=base_topic,
                                          serials=journal["serials"])
        journal["telemetry_check"] = {
            "verified": evidence.get("verified") is True,
            "observed_count": evidence["observed_count"],
            "expected_count": evidence["expected_count"],
            "reason": evidence["reason"],
        }
        _write(root, journal)
        if evidence.get("verified") is True:
            journal["readback_check"] = observe_device_reads(
                new_config, base_topic=base_topic, serials=journal["serials"])
            _write(root, journal)
        return migration_status(directory=root)


def preview_migration_cleanup(old_config, new_config, *, base_topic, directory=None):
    """Compare exact backed-up topics without modifying either broker.

    A route probe does not establish topic-specific bridge isolation. This
    preview never grants permission to publish retained deletion messages.
    """
    with _LOCK:
        root = _root(directory)
        validate_prepared_transition(old_config, new_config, base_topic=base_topic, directory=root)
        journal = _read(root / "pending.json", _MAX_JOURNAL)
        journal.pop("cleanup_preview", None)
        _write(root, journal)
        if journal.get("stage") != "route_observed" or journal.get("route_observed") is not True:
            raise ValueError("New MQTT route not previously observed")
        if (journal.get("entity_check") or {}).get("identity_preserved") is not True:
            raise ValueError("Entity identity not verified")
        if (journal.get("telemetry_check") or {}).get("verified") is not True:
            raise ValueError("Live telemetry not verified")
        if (journal.get("readback_check") or {}).get("readback_observed") is not True:
            raise ValueError("Register readback not observed")
        # Repeat route observation without invalidating the journal's historical
        # diagnostic results. No stored result is treated as deletion authority.
        if compare_ha_publish_routes(old_config, new_config).get("route_verified") is not True:
            raise ValueError("Current MQTT route not verified")
        entities = compare_entities(journal["entities_before"], read_entity_registry(), read_entity_states())
        if not entities["identity_preserved"]:
            raise ValueError("Entity identity changed")
        retained = validate_backup(_read(root / journal["backup"], _MAX_BACKUP), old_config,
                                   base_topic=base_topic, known_serials=journal["serials"],
                                   published_topics=journal["manifest"])
        old = collect_retained(old_config, retained)
        new = collect_retained(new_config, retained)
        if old.get("subscription_confirmed") is not True or new.get("subscription_confirmed") is not True:
            raise RuntimeError("Cleanup preview subscription not confirmed")
        old_values, new_values = old["retained"], new["retained"]
        # Exact byte equality is deliberately conservative; changed messages
        # need a fresh ownership assessment, not an automatic deletion.
        matching = {topic for topic, value in retained.items() if old_values.get(topic) == value}
        changed = {topic for topic, value in retained.items() if topic in old_values and old_values[topic] != value}
        missing_new = {topic for topic in matching if new_values.get(topic) != retained[topic]}
        # A matching payload on the old broker alone is not a candidate.
        candidates = matching - missing_new
        preview = {"candidate_count": len(candidates),
                   "matching_count": len(matching), "changed_count": len(changed),
                   "not_observed_count": len(set(retained) - set(old_values)),
                   "new_not_matching_count": len(missing_new),
                   "entity_unavailable_count": entities["unavailable_count"],
                   "cleanup_allowed": False,
                   "reason": "bridge_isolation_and_quiescence_unverified",
                   "bridge_isolation_verified": False,
                   "quiescence_verified": False,
                   "checked_at": int(time.time())}
        journal["cleanup_preview"] = preview
        _write(root, journal)
        return preview


def check_shared_mqtt_dependencies(old_config, new_config, *, base_topic, directory=None):
    """Refuse target migration when other registered MQTT entities depend on HA.

    An empty result is not proof of no other clients or bridges. This is a
    necessary safety check, not an isolation certificate. Disabled entries are
    included because their owners may enable them after the transition.
    """
    with _LOCK:
        root = _root(directory)
        validate_prepared_transition(old_config, new_config, base_topic=base_topic, directory=root)
        journal = _read(root / "pending.json", _MAX_JOURNAL)
        before = journal["entities_before"]
        registry = read_entity_registry()
        if not isinstance(registry, list) or any(not isinstance(row, dict) for row in registry):
            raise ValueError("Invalid entity registry")
        current = capture_entities(registry, before)
        if current != before:
            raise ValueError("Original MQTT entity identity changed")
        others = [row for row in registry if row.get("platform") == "mqtt"
                  and row.get("unique_id") not in before]
        return {"other_mqtt_entity_count": len(others), "shared_mqtt_detected": bool(others),
                "isolation_verified": False}
