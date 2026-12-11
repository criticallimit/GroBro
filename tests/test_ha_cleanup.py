from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from grobro.ha.cleanup import (
    _clean_discovery_payload,
    _configured_local_ip,
    _configured_serial,
    _detect_bat_count,
    _initialize_instance_state,
    _resolve_max_bat,
    _seconds_until_next_time_sync,
    _sync_supported_clocks,
    install_ha_cleanup_hook,
)
from grobro.ha import client as ha_client_module
from grobro.ha.device_inventory import clear_device_inventory, get_device_inventory


def test_detect_bat_count_prefers_explicit_register():
    payload = {
        "bat_cnt": 3,
        "bat2_ser_part_1": "BAT2",
        "bat3_ser_part_1": "BAT3",
        "bat4_ser_part_1": "BAT4",
    }
    assert _detect_bat_count(payload) == 3


def test_detect_bat_count_falls_back_conservatively():
    assert _detect_bat_count({}) == 1
    assert _detect_bat_count({"bat2_ser_part_1": "BAT2"}) == 2
    assert _detect_bat_count({"bat3_ser_part_1": "BAT3"}) == 3


def test_detect_bat_count_prefers_nexa_reported_quantity():
    payload = {
        "batteryPackageQuantity": 3.0,
        "bat2_ser_part_1": "NOISY",
        "bat3_ser_part_1": "NOISY",
        "bat4_ser_part_1": "NOISY",
    }
    assert _detect_bat_count(payload) == 3


def test_resolve_max_bat_does_not_assume_four(monkeypatch):
    monkeypatch.setattr(ha_client_module, "MAX_BAT", "auto")
    ha_client_module._MAX_BAT_CACHE.clear()
    assert _resolve_max_bat("0PVPTEST") == 1
    assert _resolve_max_bat("0PVPTEST", {"bat_cnt": 3}) == 3
    assert _resolve_max_bat("0PVPTEST") == 3


def test_instance_state_is_not_shared():
    first = SimpleNamespace()
    second = SimpleNamespace()
    _initialize_instance_state(first)
    _initialize_instance_state(second)
    first._config_cache["a"] = 1
    first._discovery_cache.append("a")
    first._config_read_queues["a"] = [1]
    first._read_all_active.add("a")
    assert second._config_cache == {}
    assert second._discovery_cache == []
    assert second._config_read_queues == {}
    assert second._read_all_active == set()
    assert first._config_read_lock is not second._config_read_lock
    assert first._device_timer_lock is not second._device_timer_lock


def test_configured_serial_prefers_config_and_keeps_device_id_fallback():
    client = SimpleNamespace(_config_cache={})
    assert _configured_serial(client, "0PVPTEST") == "0PVPTEST"
    client._config_cache["0PVPTEST"] = SimpleNamespace(serial_number="SERIAL-NEW")
    assert _configured_serial(client, "0PVPTEST") == "SERIAL-NEW"


def test_configured_local_ip_uses_only_valid_local_ip():
    client = SimpleNamespace(
        _config_cache={
            "0PVPTEST": SimpleNamespace(
                local_ip="192.168.1.50",
                remote_ip="203.0.113.10",
            )
        }
    )
    assert _configured_local_ip(client, "0PVPTEST") == "192.168.1.50"
    client._config_cache["0PVPTEST"].local_ip = "not-an-ip"
    assert _configured_local_ip(client, "0PVPTEST") is None


def test_clean_discovery_payload_keeps_identity_and_removes_internal_fields():
    client = SimpleNamespace(
        _config_cache={
            "0PVPTEST": SimpleNamespace(
                serial_number="SERIAL-NEW",
                local_ip="192.168.1.50",
            )
        }
    )
    data = {
        "o": {"name": "grobro", "url": "https://github.com/robertzaage/GroBro"},
        "dev": {"identifiers": ["0PVPTEST"], "serial_number": "0PVPTEST"},
        "cmps": {
            "grobro_0PVPTEST_sync_time": {
                "platform": "button",
                "name": "Sync Time",
            },
            "grobro_0PVPTEST_cmd_wifi_signal_strength": {
                "platform": "sensor",
                "name": "Wi-Fi Signal Strength",
                "unique_id": "grobro_0PVPTEST_cmd_wifi_signal_strength",
                "state_topic": "homeassistant/config/grobro/0PVPTEST/76/get",
                "command_topic": "homeassistant/config/grobro/0PVPTEST/76/set",
                "publish": True,
                "type": "sensor",
                "device_class": "signal_strength",
                "state_class": "measurement",
                "unit_of_measurement": "dBm",
            },
            "grobro_0PVPTEST_cmd_mqtt_port": {
                "platform": "number",
                "name": "MQTT Port",
                "unique_id": "grobro_0PVPTEST_cmd_mqtt_port",
                "state_topic": "homeassistant/config/grobro/0PVPTEST/18/get",
                "command_topic": "homeassistant/config/grobro/0PVPTEST/18/set",
                "publish": True,
                "type": "number",
            },
        },
    }
    cleaned = _clean_discovery_payload(client, "0PVPTEST", data)
    assert cleaned["dev"]["identifiers"] == ["0PVPTEST"]
    assert cleaned["dev"]["serial_number"] == "SERIAL-NEW"
    assert cleaned["dev"]["configuration_url"] == "http://192.168.1.50"
    assert cleaned["o"]["url"] == "https://github.com/criticallimit/GroBro"
    assert "grobro_0PVPTEST_sync_time" not in cleaned["cmps"]

    sensor = cleaned["cmps"]["grobro_0PVPTEST_cmd_wifi_signal_strength"]
    assert "command_topic" not in sensor
    assert "publish" not in sensor
    assert "type" not in sensor
    number = cleaned["cmps"]["grobro_0PVPTEST_cmd_mqtt_port"]
    assert number["command_topic"] == "homeassistant/config/grobro/0PVPTEST/18/set"


def test_identical_config_does_not_rebuild_existing_discovery():
    install_ha_cleanup_hook()
    device_id = "0PVPTEST"
    config = ha_client_module.model.DeviceConfig(
        serial_number=device_id,
        local_ip="192.168.1.50",
        sw_version="4.0.1.9",
    )

    client = object.__new__(ha_client_module.Client)
    client._config_cache = {device_id: config}
    client._discovery_cache = [device_id]
    client._discovery_signature = {device_id: (1, None)}
    client._migration_done = {device_id}
    publish_discovery = MagicMock()
    client._Client__publish_device_discovery = publish_discovery

    with patch.object(
        ha_client_module.model.DeviceConfig,
        "from_file",
        return_value=config,
    ):
        client.set_config(device_id, config)

    publish_discovery.assert_not_called()
    assert client._discovery_cache == [device_id]


def test_availability_and_online_are_retained(monkeypatch):
    install_ha_cleanup_hook()
    monkeypatch.setattr(ha_client_module, "AVAILABILITY_SENSOR", True)
    published = []

    class FakeMqtt:
        def publish(self, topic, payload=None, *args, **kwargs):
            published.append((topic, payload, kwargs))
            return SimpleNamespace()

    client = object.__new__(ha_client_module.Client)
    client._client = FakeMqtt()
    client._ha_mqtt_connected = True
    client._last_availability = {}
    client._Client__publish_availability("0PVPTEST", True)

    assert ("homeassistant/grobro/0PVPTEST/availability", "online", {"retain": True}) in published
    assert ("homeassistant/grobro/0PVPTEST/online", "ON", {"retain": True}) in published


def test_repeated_availability_state_is_not_republished(monkeypatch):
    install_ha_cleanup_hook()
    monkeypatch.setattr(ha_client_module, "AVAILABILITY_SENSOR", True)
    published = []

    class FakeMqtt:
        def publish(self, topic, payload=None, *args, **kwargs):
            published.append((topic, payload, kwargs))
            return SimpleNamespace()

    client = object.__new__(ha_client_module.Client)
    client._client = FakeMqtt()
    client._ha_mqtt_connected = True
    client._last_availability = {}
    client._Client__publish_availability("0PVPTEST", True)
    first_count = len(published)
    client._Client__publish_availability("0PVPTEST", True)
    assert len(published) == first_count
    client._Client__publish_availability("0PVPTEST", False)
    assert len(published) > first_count


def test_mqtt_reconnect_invalidates_publish_caches():
    clear_device_inventory()
    install_ha_cleanup_hook()
    client = object.__new__(ha_client_module.Client)
    _initialize_instance_state(client)
    client._client = MagicMock()
    # Seed actual device inventory as the live telemetry path does.
    from grobro.ha.device_inventory import observe_device_availability
    observe_device_availability("0PVPTEST", True)
    client._last_availability = {"0PVPTEST": True}
    client._discovery_signature = {"0PVPTEST": (3, None)}
    client._discovery_payload_cache = {"0PVPTEST": "cached"}
    client._discovery_cache = ["0PVPTEST"]
    client._Client__on_connect(None, None, None, 0, None)
    assert client._last_availability == {"0PVPTEST": False}
    assert get_device_inventory()[0]["connection_status"] == "offline"
    client._client.publish.assert_any_call("homeassistant/grobro/0PVPTEST/availability", "offline", retain=True)
    assert client._discovery_signature == {}
    assert client._discovery_payload_cache == {}
    assert client._discovery_cache == []


def test_time_sync_runs_at_noon_and_midnight():
    assert _seconds_until_next_time_sync(datetime(2026, 9, 5, 11, 0, 0)) == 3600
    assert _seconds_until_next_time_sync(datetime(2026, 9, 5, 12, 0, 0)) == 43200
    assert _seconds_until_next_time_sync(datetime(2026, 9, 5, 23, 0, 0)) == 3600


def test_time_sync_targets_every_supported_family_but_not_raq_gateway():
    calls = []
    client = SimpleNamespace(
        _config_cache={
            "0PVPTEST": object(),
            "0HVRTEST": object(),
            "QMNTEST": object(),
            "PTQTEST": object(),
            "HAQTEST": object(),
            "ZGQTEST": object(),
            "VWQTEST": object(),
            "RAQTEST": object(),
        },
        on_config_command=lambda dev, reg, value: calls.append((dev, reg, value)),
    )

    from time import monotonic

    client._device_last_seen = dict.fromkeys(client._config_cache, monotonic())
    count = _sync_supported_clocks(client, datetime(2026, 9, 5, 12, 0, 0))
    assert count == 7
    assert {dev for dev, _, _ in calls} == {
        "0PVPTEST",
        "0HVRTEST",
        "QMNTEST",
        "PTQTEST",
        "HAQTEST",
        "ZGQTEST",
        "VWQTEST",
    }
    assert all(reg == 31 for _, reg, _ in calls)
    assert all(value == "2026-09-05 12:00:00" for _, _, value in calls)


def test_config_discovery_registers_neo_in_device_inventory():
    install_ha_cleanup_hook()
    clear_device_inventory()
    device_id = "QMNTEST0000001"
    config = ha_client_module.model.DeviceConfig(serial_number=device_id)

    client = object.__new__(ha_client_module.Client)
    client._config_cache = {}
    client._discovery_cache = []
    client._discovery_signature = {}
    client._migration_done = set()
    client._Client__publish_device_discovery = MagicMock()

    with patch.object(
        ha_client_module.model.DeviceConfig,
        "from_file",
        return_value=None,
    ), patch.object(
        ha_client_module.model.DeviceConfig,
        "to_file",
        return_value=None,
    ):
        client.set_config(device_id, config)

    inventory = get_device_inventory()
    assert [(item["display_name"], item["device_id"]) for item in inventory] == [
        ("NEO", device_id)
    ]
    clear_device_inventory()


def test_restore_config_cache_registers_persisted_neo_in_inventory(tmp_path, monkeypatch):
    install_ha_cleanup_hook()
    clear_device_inventory()
    monkeypatch.chdir(tmp_path)

    device_id = "QMNTEST0000001"
    config = ha_client_module.model.DeviceConfig(serial_number=device_id)
    config.to_file(f"config_{device_id}.json")

    client = SimpleNamespace(_config_cache={})
    from grobro.ha.config_runtime import restore_config_cache_by_filename

    restore_config_cache_by_filename(client)

    assert client._config_cache[device_id].serial_number == device_id
    assert [(item["display_name"], item["device_id"]) for item in get_device_inventory()] == [
        ("NEO", device_id)
    ]
    clear_device_inventory()


def test_client_init_immediately_populates_inventory_from_persisted_config(
    tmp_path, monkeypatch
):
    install_ha_cleanup_hook()
    clear_device_inventory()
    monkeypatch.chdir(tmp_path)

    device_id = "QMNTEST0000001"
    config = ha_client_module.model.DeviceConfig(serial_number=device_id)
    config.to_file(f"config_{device_id}.json")

    class FakeMqttClient:
        def __init__(self, *args, **kwargs):
            self.on_message = None
            self.on_connect = None

        def will_set(self, *args, **kwargs):
            pass

        def username_pw_set(self, *args, **kwargs):
            pass

        def tls_set(self, *args, **kwargs):
            pass

        def tls_insecure_set(self, *args, **kwargs):
            pass

        def connect_async(self, *args, **kwargs):
            pass

    monkeypatch.setattr(ha_client_module.mqtt, "Client", FakeMqttClient)

    mqtt_config = ha_client_module.model.MQTTConfig(host="localhost", port=1883)
    ha_client_module.Client(mqtt_config)

    assert [(item["display_name"], item["device_id"]) for item in get_device_inventory()] == [
        ("NEO", device_id)
    ]
    clear_device_inventory()



def test_recovery_marks_known_devices_offline_until_fresh_telemetry():
    install_ha_cleanup_hook()

    class FakeMqtt:
        def __init__(self):
            self.published = []

        def publish(self, topic, payload=None, *args, **kwargs):
            self.published.append((topic, payload, kwargs))
            return SimpleNamespace()

    client = object.__new__(ha_client_module.Client)
    _initialize_instance_state(client)
    client._client = FakeMqtt()
    client._config_cache = {"QMNTEST0000001": object()}
    client._ha_mqtt_connected = True
    client._Client__recover_after_home_assistant_restart(None)

    assert (
        "homeassistant/grobro/QMNTEST0000001/availability",
        "offline",
        {"retain": True},
    ) in client._client.published
