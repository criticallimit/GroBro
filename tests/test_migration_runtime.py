"""Regression coverage for migration journal and registry continuity."""
import json
import pytest
from grobro.broker import migration_runtime as runtime
from grobro.broker.entity_continuity import capture_entities, compare_entities
from grobro.model.mqtt_config import MQTTConfig

SERIAL = "0PVP123456"
UID = f"grobro_{SERIAL}_soc"
TOPIC = f"homeassistant/device/{SERIAL}/config"
ROW = {"platform": "mqtt", "unique_id": UID, "entity_id": "sensor.noah_soc",
       "device_id": "device1", "disabled_by": None}
PAYLOAD = json.dumps({"o": {"url": "https://github.com/criticallimit/GroBro"},
                      "cmps": {UID: {"unique_id": UID}}}).encode()


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    old = MQTTConfig(host="old", port=1883, password="secret")
    new = MQTTConfig(host="new", port=1883)
    monkeypatch.setattr(runtime, "collect_retained", lambda *a, **k:
                        {"subscription_confirmed": True, "retained": {TOPIC: PAYLOAD}})
    monkeypatch.setattr(runtime, "read_entity_registry", lambda: [ROW])
    result = runtime.prepare_migration(old, new, base_topic="homeassistant",
                                       known_serials=[SERIAL], confirmed=True, directory=tmp_path)
    assert result["stage"] == "prepared"
    assert result["entity_count"] == 1
    assert "secret" not in (tmp_path / "pending.json").read_text()
    return old, new


def test_route_and_registry(prepared, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "compare_ha_publish_routes", lambda *a:
                        {"route_verified": True, "reason": "new_route_observed"})
    monkeypatch.setattr(runtime, "read_entity_states", lambda:
                        [{"entity_id": ROW["entity_id"], "state": "50"}])
    result = runtime.verify_migration_route(*prepared, directory=tmp_path)
    assert result["entity_check"]["identity_preserved"]
    assert result["entity_check"]["unavailable_count"] == 0
    assert result["cleanup_allowed"] is False
    monkeypatch.setattr(runtime, "compare_ha_publish_routes", lambda *a:
                        {"route_verified": False, "reason": "both_routes_observed"})
    result = runtime.verify_migration_route(*prepared, directory=tmp_path)
    assert result["stage"] == "prepared"
    assert result["entity_check"] is None


def test_changed_endpoint_rejected(prepared, tmp_path):
    with pytest.raises(ValueError, match="endpoints changed"):
        runtime.verify_migration_route(prepared[0], MQTTConfig(host="other", port=1883),
                                       directory=tmp_path)


def test_same_target_never_prepared(tmp_path):
    config = MQTTConfig(host="same", port=1883)
    with pytest.raises(ValueError, match="unchanged"):
        runtime.prepare_migration(config, config, base_topic="homeassistant",
                                  known_serials=[SERIAL], confirmed=True, directory=tmp_path)


def test_registry_changed_or_missing():
    before = capture_entities([ROW], [UID])
    result = compare_entities(before, [{**ROW, "entity_id": "sensor.renamed"}], [])
    assert not result["identity_preserved"]
    assert result["unavailable_count"] == 1
    with pytest.raises(ValueError):
        compare_entities(before, [], [])
