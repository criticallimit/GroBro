"""Upgrade contract for an existing Better GroBro 3.3.70 installation."""
import json
from pathlib import Path
from unittest.mock import patch

from grobro.ha import supervisor_config
from grobro.ha.battery_position import load_battery_ui_state
from grobro.ha_bridge import load_bridge_mqtt_configs
from grobro.broker.ha_broker import managed_ha_broker

ROOT = Path(__file__).resolve().parents[1]
# Exact option/schema lines retained from the stable 3.3.70 configuration.
OLD_OPTIONS = ["SOURCE_MQTT_HOST: homeassistant.local","SOURCE_MQTT_PORT: 7006","SOURCE_MQTT_TLS: true","SOURCE_MQTT_TLS_VERIFY: false","SOURCE_MQTT_CA_FILE: \"\"","SOURCE_MQTT_USER: \"\"","SOURCE_MQTT_PASS: \"\"","TARGET_MQTT_HOST: homeassistant.local","TARGET_MQTT_PORT: 1883","TARGET_MQTT_TLS: false","TARGET_MQTT_TLS_VERIFY: false","TARGET_MQTT_CA_FILE: \"\"","TARGET_MQTT_USER: \"\"","TARGET_MQTT_PASS: \"\"","MQTT_CLIENT_SUFFIX: \"\"","HA_BASE_TOPIC: \"homeassistant\"","GROWATT_CLOUD: false","GROWATT_CLOUD_CONFIG_FILTER: false","LOG_LEVEL: ERROR","DUMP_MESSAGES: false","DUMP_DIR: \"/share/GroBro/dump\"","REGISTER_DEBUG: false","REGISTER_DEBUG_DIR: \"/share/GroBro/register_debug\"","REGISTER_DEBUG_MAX_REGISTER: 65535","REGISTER_DEBUG_CHANGES_ONLY: true","DEVICE_TIMEOUT: 120","MAX_SLOTS: 1","MAX_BAT: \"auto\"","AVAILABILITY_SENSOR: false","TZ: \"\"","KEEP_BATTERY_POSITION: false"]
OLD_SCHEMA = ["SOURCE_MQTT_HOST: str","SOURCE_MQTT_PORT: int","SOURCE_MQTT_TLS: bool","SOURCE_MQTT_TLS_VERIFY: bool?","SOURCE_MQTT_CA_FILE: str?","SOURCE_MQTT_USER: str?","SOURCE_MQTT_PASS: password?","TARGET_MQTT_HOST: str","TARGET_MQTT_PORT: int","TARGET_MQTT_TLS: bool","TARGET_MQTT_TLS_VERIFY: bool?","TARGET_MQTT_CA_FILE: str?","TARGET_MQTT_USER: \"str?\"","TARGET_MQTT_PASS: password?","MQTT_CLIENT_SUFFIX: \"str?\"","HA_BASE_TOPIC: \"str?\"","GROWATT_CLOUD: bool","GROWATT_CLOUD_CONFIG_FILTER: bool","LOG_LEVEL: list(INFO|ERROR|DEBUG)?","DUMP_MESSAGES: bool","DUMP_DIR: \"str?\"","REGISTER_DEBUG: \"bool?\"","REGISTER_DEBUG_DIR: \"str?\"","REGISTER_DEBUG_MAX_REGISTER: \"int?\"","REGISTER_DEBUG_CHANGES_ONLY: \"bool?\"","DEVICE_TIMEOUT: \"int?\"","MAX_SLOTS: \"int?\"","MAX_BAT: \"str?\"","AVAILABILITY_SENSOR: bool","TZ: str","KEEP_BATTERY_POSITION: bool"]


def test_upgrade_keeps_addon_identity_and_legacy_schema():
    config = (ROOT / "config.yaml").read_text()
    assert 'slug: "grobro_register_debug"' in config
    assert 'version: "3.4.1"' in config
    options, schema = config.split("\noptions:\n", 1)[1].split("\nschema:\n", 1)
    assert set(OLD_OPTIONS) <= {line.strip() for line in options.splitlines()}
    assert set(OLD_SCHEMA) <= {line.strip() for line in schema.splitlines()}
    assert "DEVICE_BROKER: external" in options
    assert "HA_BROKER: external" in options
    assert "7006/tcp: null" in config and "1883/tcp: null" in config
    assert 'RUNTIME_DIR="/data/GroBro"' in (ROOT / "run.sh").read_text()


def test_legacy_options_and_battery_assignments_survive_upgrade(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    serial = "0PVP123456"
    battery = "SN00200000000001"
    path = tmp_path / "battery_manual_positions.json"
    path.write_text(json.dumps({serial: {"2": battery}}))
    before = path.read_bytes()
    options = {
        "SOURCE_MQTT_HOST": "existing-source.local", "SOURCE_MQTT_PORT": 7006,
        "SOURCE_MQTT_TLS": True, "SOURCE_MQTT_USER": "source",
        "SOURCE_MQTT_PASS": "source secret",
        "TARGET_MQTT_HOST": "existing-target.local", "TARGET_MQTT_PORT": 1883,
        "TARGET_MQTT_TLS": False, "TARGET_MQTT_USER": "target",
        "TARGET_MQTT_PASS": "target secret", "HA_BASE_TOPIC": "custom-ha",
        "KEEP_BATTERY_POSITION": True, "GROWATT_CLOUD": True,
    }
    for key in ("DEVICE_BROKER", "HA_BROKER"):
        monkeypatch.delenv(key, raising=False)
    for key, value in options.items():
        monkeypatch.setenv(key, str(value))
    with patch.object(supervisor_config, "_addon_info", return_value={"options": options, "version": "3.4.1"}), patch.object(supervisor_config, "get_home_assistant_language", return_value="de"), patch.object(supervisor_config, "_supervisor_request") as request:
        effective = supervisor_config.get_addon_options()["options"]
        assert effective["DEVICE_BROKER"] == effective["HA_BROKER"] == "external"
        assert all(effective[key] == value for key, value in options.items())
        saved = supervisor_config.save_addon_options({"LOG_LEVEL": "INFO"}, allow_mode_transition=False)
        assert all(saved[key] == value for key, value in options.items())
        request.assert_called_once()
    source, target, _ = load_bridge_mqtt_configs()
    assert (source.host, source.port, source.password) == ("existing-source.local", 7006, "source secret")
    assert (target.host, target.port, target.password) == ("existing-target.local", 1883, "target secret")
    with patch("grobro.broker.ha_broker.subprocess.Popen") as popen:
        with managed_ha_broker():
            pass
        popen.assert_not_called()
    state = load_battery_ui_state()
    assert state["keep_battery_position"]
    assert state["devices"][0]["manual"]["2"] == battery
    assert path.read_bytes() == before
