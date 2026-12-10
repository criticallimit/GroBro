"""NEXA weekday runtime integration checks using a fake MQTT transport."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from grobro.ha.nexa_weekday_runtime import (
    handle_weekday_command, initialize_weekdays_on_telemetry, invalidate_weekdays, observe_weekday_word,
)
from grobro.model.modbus_function import GrowattModbusFunction

NEXA = "0HVR0000TEST0001"


def _client():
    return SimpleNamespace(
        on_command=Mock(return_value=(0, 1)),
        config_reads_ready=Mock(return_value=True),
        _client=Mock(),
    )


def _observe(client, word):
    return observe_weekday_word(client, NEXA, "slot1_weekdays_raw", word,
                                base_topic="homeassistant", max_slots=1)


def _edit(client, day, value, **kw):
    return handle_weekday_command(client, NEXA, f"slot1_{day}", value, max_slots=1, **kw)


def _writes(client):
    return [call.args[0].value for call in client.on_command.call_args_list
            if call.args[0].function == GrowattModbusFunction.PRESET_SINGLE_REGISTER]


def test_unknown_register_reads_first_and_does_not_write():
    client = _client()
    assert _edit(client, "monday", "OFF")
    assert _writes(client) == []
    cmd = client.on_command.call_args.args[0]
    assert cmd.register_no == 342
    assert cmd.function == GrowattModbusFunction.READ_SINGLE_REGISTER
    _observe(client, 0)
    assert _writes(client) == []


def test_sequential_changes_only_follow_matching_confirmation():
    client = _client()
    _observe(client, 0x8001)
    _edit(client, "tuesday", "ON")
    _edit(client, "wednesday", "ON")
    assert _writes(client) == [0x8003]
    assert _observe(client, 0x8001)
    assert _writes(client) == [0x8003]
    assert _observe(client, 0x8003)
    assert _writes(client) == [0x8003, 0x8007]
    assert _observe(client, 0x8007)
    assert _writes(client) == [0x8003, 0x8007]
    client._client.publish.assert_any_call(
        f"homeassistant/switch/grobro/{NEXA}/slot1_wednesday/get", "ON", retain=False)


def test_late_confirmation_does_not_replay_queued_change():
    client = _client()
    with patch("grobro.ha.nexa_weekday_runtime.time.monotonic", return_value=100):
        _observe(client, 1)
        _edit(client, "tuesday", "ON")
        _edit(client, "wednesday", "ON")
    with patch("grobro.ha.nexa_weekday_runtime.time.monotonic", return_value=111):
        _observe(client, 3)
    assert _writes(client) == [3]


def test_reconnect_discards_queued_intent_and_retained_commands():
    client = _client()
    _observe(client, 1)
    _edit(client, "tuesday", "ON")
    _edit(client, "wednesday", "ON")
    invalidate_weekdays(client)
    _observe(client, 3)
    _edit(client, "friday", "ON", retained=True)
    assert _writes(client) == [3]


def test_transport_rejection_invalidates_confirmation():
    client = _client()
    _observe(client, 1)
    client.on_command.return_value = (4, 1)
    _edit(client, "tuesday", "ON")
    client.on_command.return_value = (0, 2)
    _edit(client, "wednesday", "ON")
    assert _writes(client) == [3]
    assert client.on_command.call_args.args[0].function == GrowattModbusFunction.READ_SINGLE_REGISTER


def test_startup_reads_configured_slots_once_then_stops():
    client = _client()
    client._ha_mqtt_connected = True
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=2)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=2)
    assert [call.args[0].register_no for call in client.on_command.call_args_list] == [342]
    _observe(client, 0)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=2)
    assert [call.args[0].register_no for call in client.on_command.call_args_list] == [342, 344]
    observe_weekday_word(client, NEXA, "slot2_weekdays_raw", 1,
                         base_topic="homeassistant", max_slots=2)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=2)
    assert client.on_command.call_count == 2
    assert _writes(client) == []


def test_unanswered_startup_reads_are_bounded():
    client = _client()
    client._ha_mqtt_connected = True
    with patch("grobro.ha.nexa_weekday_runtime.time.monotonic") as clock:
        for moment in (0, 1, 11, 12, 22, 33, 1000):
            clock.return_value = moment
            initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    assert client.on_command.call_count == 2
    assert _writes(client) == []


def test_startup_only_when_both_mqtt_connections_ready():
    client = _client()
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    client._ha_mqtt_connected = True
    client.config_reads_ready.return_value = False
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    assert client.on_command.call_count == 0
    client.config_reads_ready.return_value = True
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    assert client.on_command.call_count == 1
    invalidate_weekdays(client)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    assert client.on_command.call_count == 2


def test_confirmed_weekday_publish_retries_only_rejected_state_without_device_query():
    client = _client()
    client._ha_mqtt_connected = True
    client._client.publish.side_effect = [(4, 1)] + [(0, 1)] * 6
    _observe(client, 0)
    assert client._client.publish.call_count == 7
    client._client.publish.side_effect = None
    client._client.publish.return_value = (0, 2)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    assert client._client.publish.call_count == 8
    client._client.publish.assert_called_with(
        f"homeassistant/switch/grobro/{NEXA}/slot1_monday/get", "ON", retain=False)
    initialize_weekdays_on_telemetry(client, NEXA, max_slots=1)
    _observe(client, 0)
    assert client._client.publish.call_count == 8
    assert client.on_command.call_count == 0


def test_confirmed_weekday_changes_publish_only_changed_days():
    client = _client()
    _observe(client, 0)
    _observe(client, 0x3F)
    assert client._client.publish.call_count == 8
    client._client.publish.assert_called_with(
        f"homeassistant/switch/grobro/{NEXA}/slot1_sunday/get", "OFF", retain=False)
    assert client.on_command.call_count == 0
