"""Exercise scoped migration primitives against two isolated real MQTT brokers."""
import json
import os
import uuid

import paho.mqtt.publish as publish
import pytest

from grobro.broker.cleanup import preview_owned_topics
from grobro.broker.retain_backup import save_backup
from grobro.broker.retain_delete import delete_backed_up
from grobro.broker.retain_restore import restore_missing
from grobro.broker.retain_snapshot import collect_retained
from grobro.model.mqtt_config import MQTTConfig


@pytest.mark.integration
def test_retired_broker_cleanup_and_rollback_preserve_other_clients(tmp_path):
    host = os.getenv("E2E_MQTT_HOST")
    old_port = os.getenv("E2E_MQTT_PORT")
    new_port = os.getenv("E2E_MQTT_TARGET_PORT")
    if not (host and old_port and new_port):
        pytest.skip("Two dedicated integration test brokers required")
    assert old_port != new_port
    old = MQTTConfig(host=host, port=int(old_port))
    new = MQTTConfig(host=host, port=int(new_port))
    base = "migration-test-" + uuid.uuid4().hex
    serial = "0PVP123456"
    owned = f"{base}/device/{serial}/config"
    state = f"{base}/grobro/{serial}/state"
    command = f"{base}/config/grobro/{serial}/17/set"
    zigbee = f"{base}/zigbee2mqtt/office"
    shelly = f"{base}/shelly/power"
    foreign = f"{base}/device/OTHER123/config"
    discovery = json.dumps({
        "o": {"url": "https://github.com/criticallimit/GroBro"},
        "cmps": {f"grobro_{serial}_soc": {"unique_id": f"grobro_{serial}_soc"}},
    }).encode()
    original = {owned: discovery, state: b"42", command: b"test-command",
                zigbee: b"on", shelly: b"123", foreign: b'{"o":{"url":"other"}}'}
    expected_owned = {owned: discovery, state: b"42"}
    unrelated = {topic: value for topic, value in original.items() if topic not in expected_owned}

    def write(config, values):
        publish.multiple([{"topic": topic, "payload": payload, "qos": 1, "retain": True}
                          for topic, payload in values.items()],
                         hostname=config.host, port=config.port)

    def read(config):
        return collect_retained(config, original, timeout=8, settle=0.5)["retained"]

    try:
        write(old, original)
        write(new, expected_owned)
        snapshot = read(old)
        assert snapshot == original
        assert read(new) == expected_owned
        assert preview_owned_topics(snapshot, base_topic=base, known_serials=[serial],
                                    published_topics=[state]) == sorted(expected_owned)
        path = save_backup(old, snapshot, base_topic=base, known_serials=[serial],
                           published_topics=[state], directory=tmp_path)
        backup = json.loads(path.read_text())
        options = dict(base_topic=base, known_serials=[serial], published_topics=[state],
                       confirmed=True, isolated_endpoint_verified=True)
        with pytest.raises(ValueError):
            delete_backed_up(new, backup, migration_verified=True, **options)
        assert read(new) == expected_owned
        result = delete_backed_up(old, backup, migration_verified=True, **options)
        assert result["deleted"] == sorted(expected_owned)
        assert read(old) == unrelated
        assert read(new) == expected_owned
        restored = restore_missing(old, backup, **options)
        assert restored["restored"] == sorted(expected_owned)
        assert read(old) == original
        assert read(new) == expected_owned
    finally:
        for broker in (old, new):
            write(broker, {topic: b"" for topic in original})
