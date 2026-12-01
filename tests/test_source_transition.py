"""Source-only transition regression tests."""
from unittest.mock import Mock
import pytest
from grobro.broker import source_transition as transition


@pytest.fixture
def env(monkeypatch):
    options = {"DEVICE_BROKER": "external", "HA_BROKER": "external",
               "SOURCE_MQTT_HOST": "old", "SOURCE_MQTT_PORT": 7006,
               "DEVICE_BROKER_ALLOW": "0PVP123456"}
    network = {"7006/tcp": 17006}
    status = {"source_mode": "external", "source_connected": True,
              "target_mode": "external", "target_connected": True}
    monkeypatch.setenv("DEVICE_BROKER_PORT", "7006")
    monkeypatch.setattr(transition, "_addon_info", lambda: {
        "options": dict(options), "network": dict(network)})
    monkeypatch.setattr(transition, "snapshot", lambda: dict(status))
    save = Mock(side_effect=lambda patch: {**options, **patch})
    monkeypatch.setattr(transition, "save_addon_options", save)
    return options, network, status, save


def test_source_activation_only_changes_source(env):
    options, network, status, save = env
    result = transition.activate_device_broker(confirmed=True)
    save.assert_called_once_with({"DEVICE_BROKER": "builtin"})
    assert result["target_mode"] == "external"
    assert result["device_endpoints_changed"] is False
    assert result["cleanup_allowed"] is False


@pytest.mark.parametrize("failure", ["confirmation", "mapping", "target", "certificate", "mode", "allowlist"])
def test_source_activation_fails_closed(env, failure):
    options, network, status, save = env
    confirmed = True
    if failure == "confirmation":
        confirmed = False
    elif failure == "mapping":
        network["7006/tcp"] = None
    elif failure == "target":
        status["target_connected"] = False
    elif failure == "certificate":
        options["DEVICE_BROKER_CERT"] = "cert.pem"
    elif failure == "allowlist":
        options["DEVICE_BROKER_ALLOW"] = ""
    elif failure == "mode":
        status["source_mode"] = "builtin"
    with pytest.raises(ValueError):
        transition.activate_device_broker(confirmed=confirmed)
    save.assert_not_called()


def test_source_rollback_when_internal_failed(env):
    options, network, status, save = env
    options["DEVICE_BROKER"] = "builtin"
    status.update(source_mode="builtin", source_connected=False)
    result = transition.restore_external_device_broker(confirmed=True)
    save.assert_called_once_with({"DEVICE_BROKER": "external"})
    assert result["target_mode"] == "external"
    assert result["device_endpoints_changed"] is False


def test_source_rollback_requires_confirmation(env):
    options, network, status, save = env
    with pytest.raises(ValueError):
        transition.restore_external_device_broker()
    save.assert_not_called()
