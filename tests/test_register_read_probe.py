"""Read-only register selection and migration probe regression tests."""
import pytest
from grobro.broker import register_read_probe as probe
from grobro.broker.read_observation import note_request, note_dispatch, note_response
from grobro.model.mqtt_config import MQTTConfig


@pytest.mark.parametrize("device,name", [
    ("0PVP123456", "default_power"),
    ("0HVR123456", "default_power"),
    ("QMN123456", "output_power_limit"),
    ("PTQ123456", "output_power_limit"),
    ("ZGQ123456", "output_power_limit"),
    ("RAQ123456", None),
    ("HAQ123456", None),
    ("VWQ123456", None),
    ("UNKNOWN", None),
])
def test_probe_selection(device, name):
    assert probe.select_probe_register(device) == name


def test_read_only_probe(monkeypatch):
    def service(method, path, payload):
        assert method == "POST"
        assert path == "/homeassistant/api/services/mqtt/publish"
        assert payload["topic"] == "homeassistant/button/grobro/0PVP123456/default_power/read"
        assert payload["retain"] is False
        item = note_request("0PVP123456", "default_power", payload["payload"].encode(), False)
        assert item is not None
        note_dispatch(item, True)
        note_response("0PVP123456", "default_power")
    monkeypatch.setattr(probe, "_supervisor_request", service)
    result = probe.observe_register_read(MQTTConfig(host="test", port=1883),
        base_topic="homeassistant", device_id="0PVP123456", register_name="default_power")
    assert result["readback_observed"] is True
    assert result["commands_verified"] is False


def test_unsupported_device_never_verified(monkeypatch):
    monkeypatch.setattr(probe, "observe_register_read", lambda *a, **k: {"readback_observed": True})
    result = probe.observe_device_reads(None, base_topic="homeassistant",
                                        serials=["0PVP123456", "RAQ123456"])
    assert result["observed_count"] == 1
    assert result["unsupported_count"] == 1
    assert result["readback_observed"] is False
    assert result["commands_verified"] is False
