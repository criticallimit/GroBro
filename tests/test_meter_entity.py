from datetime import datetime, timezone
from unittest.mock import Mock, patch

import pytest

from grobro.ha.meter_entity import (
    parse_power_state, read_power_entity, list_power_entities, valid_power_entity_id,
)
from grobro.ha.meter_runtime import ExternalMeter


def state(value="125", unit="W", timestamp=1000):
    return {"entity_id": "sensor.grid_power", "state": value,
            "attributes": {"device_class": "power", "unit_of_measurement": unit},
            "last_reported": datetime.fromtimestamp(timestamp, timezone.utc).isoformat()}


@pytest.mark.parametrize("value,unit,expected", [("125","W",125), ("-0.25","kW",-250), ("0","W",0)])
def test_power_units(value, unit, expected):
    reading = parse_power_state(state(value, unit), wall_now=1005, monotonic_now=50)
    assert reading.watts == expected
    assert reading.received == 45


@pytest.mark.parametrize("value,unit,timestamp", [
    ("unavailable","W",1000), ("unknown","W",1000), ("nan","W",1000),
    ("inf","W",1000), ("1","kWh",1000), ("70","kW",1000),
    ("100","W",940), ("100","W",1010), (True,"W",1000),
])
def test_bad_or_old_power(value, unit, timestamp):
    assert parse_power_state(state(value, unit, timestamp), wall_now=1000, monotonic_now=50) is None


def test_repeated_api_reads_do_not_refresh_old_measurement():
    meter = ExternalMeter("", "0PVPTEST", entity="sensor.grid_power")
    send = Mock(return_value=(0, None))
    meter.receive_entity(parse_power_state(state(), wall_now=1000, monotonic_now=100))
    meter.tick(send, ready=True, now=100)
    meter.receive_entity(parse_power_state(state(), wall_now=1040, monotonic_now=140))
    assert meter.received == 100
    meter.tick(send, ready=True, now=160)
    assert not meter.active
    assert send.call_args.args[0].values == b"\x00" * 6


def test_entity_priority_and_legacy_mqtt(monkeypatch):
    monkeypatch.setenv("METER_DEVICE", "0PVPTEST")
    monkeypatch.setenv("METER_TOPIC", "meter/power")
    monkeypatch.setenv("METER_ENTITY", "sensor.grid_power")
    meter = ExternalMeter.from_env()
    assert meter.entity == "sensor.grid_power" and meter.topic == ""
    monkeypatch.setenv("METER_ENTITY", "")
    assert ExternalMeter.from_env().topic == "meter/power"


def test_api_path_and_filtered_sensor_list():
    with patch("grobro.ha.supervisor_config._supervisor_request", return_value=state()) as request:
        read_power_entity("sensor.grid_power")
        request.assert_called_once_with("GET", "/homeassistant/api/states/sensor.grid_power")
    with patch("grobro.ha.supervisor_config._supervisor_request", return_value=[state(), state(unit="kWh")]):
        assert list_power_entities() == [{"entity_id":"sensor.grid_power","name":"sensor.grid_power","unit":"W"}]


@pytest.mark.parametrize("entity", ["switch.test", "sensor.foo/bar", "sensor.", "sensor.foo?x"])
def test_invalid_entity_id(entity):
    assert not valid_power_entity_id(entity)
    assert read_power_entity(entity) is None


def test_entity_reader_failure_and_stop():
    from grobro.ha.meter_entity import EntityMeterReader

    readings = []
    def callback(reader, reading):
        readings.append(reading)
        reader.stop()

    reader = EntityMeterReader("sensor.grid_power", callback)
    with patch("grobro.ha.meter_entity.read_power_entity", side_effect=OSError("offline")):
        reader._run()
    assert readings == [None]


def test_entity_config_validation():
    from grobro.ha.supervisor_config import normalize_options, SupervisorConfigError

    assert normalize_options({"METER_ENTITY": " sensor.grid_power "}) == {"METER_ENTITY": "sensor.grid_power"}
    assert normalize_options({"METER_ENTITY": ""}) == {"METER_ENTITY": ""}
    with pytest.raises(SupervisorConfigError):
        normalize_options({"METER_ENTITY": "switch.test"})
