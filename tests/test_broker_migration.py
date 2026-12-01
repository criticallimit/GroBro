"""Safety regression tests for broker migration primitives."""
import copy
import json
from unittest.mock import patch

import pytest

from grobro.broker.auto import select_broker
from grobro.broker.cleanup import preview_owned_topics
from grobro.broker.retain_backup import save_backup, validate_backup
from grobro.broker.retain_delete import delete_backed_up
from grobro.broker.retain_restore import restore_missing
from grobro.broker.retain_snapshot import exact_topics
from grobro.model.mqtt_config import MQTTConfig

SERIAL = "0PVP123456"
BASE = "homeassistant"
TOPIC = f"{BASE}/device/{SERIAL}/config"
STATE = f"{BASE}/grobro/{SERIAL}/state"
COMMAND = f"{BASE}/config/grobro/{SERIAL}/17/set"
OTHER = "zigbee2mqtt/office"
PAYLOAD = json.dumps({"o": {"url": "https://github.com/criticallimit/GroBro"},
                      "cmps": {f"grobro_{SERIAL}_soc": {"unique_id": f"grobro_{SERIAL}_soc"}}}).encode()


@pytest.mark.parametrize("available,providers,entries,expected", [
    (True, ["core_mosquitto"], [], "registered_service"),
    (True, ["core_mosquitto"], [{"domain": "mqtt"}], "existing_service_confirmation_required"),
    (False, [], [], "no_existing_mqtt"),
    (False, ["core_mosquitto"], [], "existing_provider_unavailable"),
    (False, [], [{"domain": "mqtt"}], "existing_integration_unknown_broker"),
    (False, [], None, "integration_status_unknown"),
])
def test_auto_selection(available, providers, entries, expected):
    result = select_broker(services={"services": [{"slug": "mqtt", "available": available,
                                                   "providers": providers}]}, mqtt_entries=entries)
    assert result["reason"] == expected


def test_manual_target_preserved():
    assert select_broker(services=None, mqtt_entries=None, manual_target=True)["mode"] == "external"


def test_cleanup_scope():
    retained = {TOPIC: PAYLOAD, STATE: b"42", COMMAND: b"1", OTHER: b"on",
                f"{BASE}/status": b"online", f"{BASE}/device/QMN999999/config": PAYLOAD}
    assert preview_owned_topics(retained, base_topic=BASE, known_serials=[SERIAL],
                                published_topics=retained) == sorted([TOPIC, STATE])
    assert exact_topics(BASE, [SERIAL], retained) == sorted([TOPIC, STATE])
    assert preview_owned_topics(retained, base_topic=BASE, known_serials=[SERIAL]) == [TOPIC]


def test_foreign_discovery_never_owned():
    assert preview_owned_topics({TOPIC: b'{"o":{"url":"other"}}'}, base_topic=BASE,
                                known_serials=[SERIAL], published_topics=[TOPIC]) == []


@pytest.fixture
def saved(tmp_path):
    config = MQTTConfig(host="old-broker", port=1883, username="private-user", password="private-pass")
    path = save_backup(config, {TOPIC: PAYLOAD, OTHER: b"on"}, base_topic=BASE,
                       known_serials=[SERIAL], directory=tmp_path)
    raw = path.read_text()
    assert "private-user" not in raw and "private-pass" not in raw and OTHER not in raw
    assert path.stat().st_mode & 0o077 == 0
    return config, json.loads(raw)


def test_backup_validated(saved):
    config, backup = saved
    assert validate_backup(backup, config, base_topic=BASE, known_serials=[SERIAL]) == {TOPIC: PAYLOAD}


@pytest.mark.parametrize("mutation", ["endpoint", "checksum", "duplicate", "prefix", "topic"])
def test_backup_rejects_changes(saved, mutation):
    config, original = saved
    backup = copy.deepcopy(original)
    if mutation == "endpoint":
        backup["endpoint"]["host"] = "new-broker"
    elif mutation == "checksum":
        backup["messages"][0]["sha256"] = "invalid"
    elif mutation == "duplicate":
        backup["messages"].append(backup["messages"][0])
    elif mutation == "prefix":
        backup["base_topic"] = "other"
    else:
        backup["messages"][0]["topic"] = OTHER
    with pytest.raises(ValueError):
        validate_backup(backup, config, base_topic=BASE, known_serials=[SERIAL])


@pytest.mark.parametrize("flags", [{}, {"confirmed": True},
    {"confirmed": True, "migration_verified": True},
    {"confirmed": True, "isolated_endpoint_verified": True}])
def test_delete_confirmation_required(saved, flags):
    config, backup = saved
    with patch("grobro.broker.retain_delete.collect_retained") as snapshot:
        with pytest.raises(ValueError):
            delete_backed_up(config, backup, base_topic=BASE, known_serials=[SERIAL], **flags)
        snapshot.assert_not_called()


def test_restore_confirmation_required(saved):
    config, backup = saved
    with patch("grobro.broker.retain_restore.collect_retained") as snapshot:
        with pytest.raises(ValueError):
            restore_missing(config, backup, base_topic=BASE, known_serials=[SERIAL], confirmed=True)
        snapshot.assert_not_called()


@pytest.mark.parametrize("module,action,flags", [
    ("retain_delete", delete_backed_up, {"migration_verified": True}),
    ("retain_restore", restore_missing, {}),
])
def test_changed_message_blocks_writes(saved, module, action, flags):
    config, backup = saved
    with patch(f"grobro.broker.{module}.collect_retained",
               return_value={"subscription_confirmed": True, "retained": {TOPIC: b"changed"}}), patch(
                   f"grobro.broker.{module}.mqtt.Client") as client:
        with pytest.raises(RuntimeError, match="changed"):
            action(config, backup, base_topic=BASE, known_serials=[SERIAL],
                   confirmed=True, isolated_endpoint_verified=True, **flags)
        client.assert_not_called()
