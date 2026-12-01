"""Guarded broker transition regression tests; no real Core changes."""
from unittest.mock import Mock

import pytest

from grobro.broker import internal_transition as transition


@pytest.fixture
def env(monkeypatch, tmp_path):
    options = {"HA_BROKER": "external", "TARGET_MQTT_HOST": "old",
               "TARGET_MQTT_PORT": 1883, "HA_BROKER_USER": "internal",
               "HA_BROKER_PASS": "secret", "HA_BASE_TOPIC": "homeassistant"}
    state = {"target_mode": "external", "target_connected": True}
    monkeypatch.setenv("HA_BASE_TOPIC", "homeassistant")
    monkeypatch.setattr(transition, "_addon_info", lambda: {"options": dict(options)})
    monkeypatch.setattr(transition, "snapshot", lambda: dict(state))
    validate = Mock(return_value={"prepared": True})
    probe = Mock(return_value={"route_verified": True})
    save = Mock(side_effect=lambda patch: {**options, **patch})
    monkeypatch.setattr(transition, "validate_prepared_transition", validate)
    monkeypatch.setattr(transition, "check_shared_mqtt_dependencies", Mock(return_value={"shared_mqtt_detected": False}))
    monkeypatch.setattr(transition, "verify_ha_publish_route", probe)
    monkeypatch.setattr(transition, "save_addon_options", save)
    return options, state, validate, probe, save, tmp_path


def test_activate_preserves_other_options(env):
    options, state, validate, probe, save, directory = env
    result = transition.change_internal_transition(target="builtin", confirmed=True, directory=directory)
    save.assert_called_once_with({"HA_BROKER": "builtin"})
    validate.assert_called_once()
    probe.assert_called_once()
    assert result["restart_required"] is True
    assert result["ha_integration_reconfigured"] is False
    assert result["cleanup_allowed"] is False


def test_rollback_even_if_internal_disconnected(env):
    options, state, validate, probe, save, directory = env
    options["HA_BROKER"] = "builtin"
    state.update(target_mode="builtin", target_connected=False)
    result = transition.change_internal_transition(target="external", confirmed=True, directory=directory)
    save.assert_called_once_with({"HA_BROKER": "external"})
    assert result["cleanup_allowed"] is False


@pytest.mark.parametrize("failure", ["confirmation", "backup", "route", "mode", "disconnected", "prefix"])
def test_failed_checks_never_save(env, failure):
    options, state, validate, probe, save, directory = env
    confirmed = True
    if failure == "confirmation":
        confirmed = False
    elif failure == "backup":
        validate.side_effect = ValueError("Invalid backup")
    elif failure == "route":
        probe.return_value = {"route_verified": False}
    elif failure == "mode":
        state["target_mode"] = "builtin"
    elif failure == "disconnected":
        state["target_connected"] = False
    elif failure == "prefix":
        options["HA_BASE_TOPIC"] = "changed"
    with pytest.raises(ValueError):
        transition.change_internal_transition(target="builtin", confirmed=confirmed, directory=directory)
    save.assert_not_called()


def test_rollback_unverified_old_route_never_saves(env):
    options, state, validate, probe, save, directory = env
    options["HA_BROKER"] = "builtin"
    state["target_mode"] = "builtin"
    probe.return_value = {"route_verified": False}
    with pytest.raises(ValueError):
        transition.change_internal_transition(target="external", confirmed=True, directory=directory)
    save.assert_not_called()


def test_option_race_never_saves(env):
    options, state, validate, probe, save, directory = env
    def changed(*args):
        options["TARGET_MQTT_HOST"] = "different"
        return {"route_verified": True}
    probe.side_effect = changed
    with pytest.raises(ValueError, match="changed"):
        transition.change_internal_transition(target="builtin", confirmed=True, directory=directory)
    save.assert_not_called()


def test_shared_broker_never_switches(env, monkeypatch):
    options, state, validate, probe, save, directory = env
    monkeypatch.setattr(transition, "check_shared_mqtt_dependencies",
                        Mock(return_value={"shared_mqtt_detected": True}))
    with pytest.raises(ValueError, match="Other MQTT entities"):
        transition.change_internal_transition(target="builtin", confirmed=True, directory=directory)
    save.assert_not_called()
    probe.assert_not_called()


def test_single_action_prepares_then_switches(env, monkeypatch):
    _, _, _, _, _, directory = env
    prepare = Mock()
    change = Mock(return_value={"mode": "builtin", "restart_required": True})
    monkeypatch.setattr(transition, "prepare_internal_transition", prepare)
    monkeypatch.setattr(transition, "change_internal_transition", change)
    result = transition.switch_ha_broker(target="builtin", confirmed=True, directory=directory)
    prepare.assert_called_once_with(confirmed=True, directory=directory)
    change.assert_called_once_with(target="builtin", confirmed=True, directory=directory)
    assert result["restart_required"] is True


def test_single_action_does_not_change_same_mode(env, monkeypatch):
    _, _, _, _, _, directory = env
    prepare = Mock()
    change = Mock()
    monkeypatch.setattr(transition, "prepare_internal_transition", prepare)
    monkeypatch.setattr(transition, "change_internal_transition", change)
    result = transition.switch_ha_broker(target="external", confirmed=True, directory=directory)
    assert result["restart_required"] is False
    prepare.assert_not_called()
    change.assert_not_called()


def test_single_action_keeps_shared_device_guard(env, monkeypatch):
    _, _, _, _, save, directory = env
    monkeypatch.setattr(transition, "prepare_internal_transition", Mock())
    monkeypatch.setattr(transition, "check_shared_mqtt_dependencies", Mock(return_value={"shared_mqtt_detected": True}))
    with pytest.raises(ValueError, match="Other MQTT entities"):
        transition.switch_ha_broker(target="builtin", confirmed=True, directory=directory)
    save.assert_not_called()


def test_single_action_can_restore_external(env, monkeypatch):
    options, state, _, _, save, directory = env
    options["HA_BROKER"] = "builtin"
    state["target_mode"] = "builtin"
    prepare = Mock()
    monkeypatch.setattr(transition, "prepare_internal_transition", prepare)
    result = transition.switch_ha_broker(target="external", confirmed=True, directory=directory)
    assert result["restart_required"]
    prepare.assert_not_called()
    save.assert_called_once_with({"HA_BROKER": "external"})
