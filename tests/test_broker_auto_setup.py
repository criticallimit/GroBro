"""Safety regression tests for Supervisor-assisted MQTT onboarding."""
from unittest.mock import Mock, patch

import pytest

from grobro.broker.auto import apply_new_install_recommendation, prepare_new_install_options
from grobro.broker.supervisor_service import register_internal_service

SLUG = "local_grobro_register_debug"
HOST = "local-grobro-register-debug"
INTERNAL = {"mode": "builtin", "reason": "no_existing_mqtt"}
EXTERNAL = {"mode": "external", "reason": "registered_service"}
CREDS = ("better-grobro", "test-secret")
SERVICE = {"host": HOST, "port": 1883, "username": CREDS[0], "password": CREDS[1],
           "ssl": False, "protocol": "3.1.1"}
INFO = {"slug": SLUG, "hostname": HOST, "options": {
    "HA_BROKER": "builtin", "HA_BROKER_USER": CREDS[0], "HA_BROKER_PASS": CREDS[1]}}


def services(available, providers):
    return {"services": [{"slug": "mqtt", "available": available, "providers": providers}]}


def test_generated_credentials_are_stable_when_present():
    first = prepare_new_install_options(INTERNAL, {})
    second = prepare_new_install_options(INTERNAL, first)
    assert first == second
    assert first["HA_BROKER"] == "builtin"
    assert len(first["HA_BROKER_PASS"]) >= 40
    assert first["HA_BROKER_PASS"] != prepare_new_install_options(INTERNAL, {})["HA_BROKER_PASS"]


def test_external_tls_enables_verification():
    patch_options = prepare_new_install_options(EXTERNAL, {}, {**SERVICE, "ssl": True})
    assert patch_options["TARGET_MQTT_TLS"] is True
    assert patch_options["TARGET_MQTT_TLS_VERIFY"] is True
    assert patch_options["TARGET_MQTT_PASS"] == CREDS[1]


@pytest.mark.parametrize("changes", [{"port": True}, {"port": 0}, {"ssl": "false"},
                                     {"host": ""}, {"protocol": "3.1"}])
def test_bad_service_details_rejected(changes):
    with pytest.raises(ValueError):
        prepare_new_install_options(EXTERNAL, {}, {**SERVICE, **changes})


def test_existing_install_not_applied(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config_QMN123456.json").write_text("{}")
    with patch("grobro.broker.auto._addon_info", return_value={"slug": SLUG, "options": {}}), patch(
        "grobro.broker.auto.save_addon_options"
    ) as save:
        with pytest.raises(ValueError, match="Existing device"):
            apply_new_install_recommendation(confirmed=True)
        save.assert_not_called()


def test_explicit_new_install_config_saved_without_leaking_password(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with patch("grobro.broker.auto._addon_info", return_value={"slug": SLUG, "options": {}}), patch(
        "grobro.broker.auto.inspect_environment", return_value=INTERNAL
    ), patch("grobro.ha.device_inventory.get_device_inventory", return_value=[]), patch(
        "grobro.broker.auto.save_addon_options"
    ) as save:
        result = apply_new_install_recommendation(confirmed=True)
        assert result == {"mode": "builtin", "restart_required": True, "ha_integration_configured": False}
        assert save.call_args.args[0]["HA_BROKER"] == "builtin"


def test_environment_changes_block_save(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with patch("grobro.broker.auto._addon_info", return_value={"slug": SLUG, "options": {}}), patch(
        "grobro.broker.auto.inspect_environment", side_effect=[INTERNAL, EXTERNAL]
    ), patch("grobro.ha.device_inventory.get_device_inventory", return_value=[]), patch(
        "grobro.broker.auto.save_addon_options"
    ) as save:
        with pytest.raises(ValueError, match="changed"):
            apply_new_install_recommendation(confirmed=True)
        save.assert_not_called()


def test_service_registration_and_discovery():
    api = Mock(side_effect=[services(False, [SLUG]), [], None, {**SERVICE, "addon": SLUG}, [], {"uuid": "id"}])
    with patch("grobro.broker.supervisor_service._addon_info", return_value=INFO), patch(
        "grobro.broker.supervisor_service._supervisor_request", api
    ):
        result = register_internal_service(confirmed=True, broker_ready=True, credentials=CREDS)
    assert result == {"registered": True, "discovery_announced": True, "integration_present": False}
    assert [call.args[:2] for call in api.call_args_list if call.args[0] != "GET"] == [
        ("POST", "/services/mqtt"), ("POST", "/discovery")]
    assert "password" not in result


def test_existing_foreign_provider_is_never_replaced():
    api = Mock(side_effect=[services(True, ["core_mosquitto"]), [{"domain": "mqtt"}],
                            {**SERVICE, "addon": "core_mosquitto"}])
    with patch("grobro.broker.supervisor_service._addon_info", return_value=INFO), patch(
        "grobro.broker.supervisor_service._supervisor_request", api
    ):
        with pytest.raises(ValueError, match="Another MQTT"):
            register_internal_service(confirmed=True, broker_ready=True, credentials=CREDS)
    assert all(call.args[0] == "GET" for call in api.call_args_list)


def test_existing_integration_not_recreated():
    registered = {**SERVICE, "app": SLUG}
    api = Mock(side_effect=[services(True, [SLUG]), [{"domain": "mqtt"}],
                            registered, registered, [{"domain": "mqtt"}]])
    with patch("grobro.broker.supervisor_service._addon_info", return_value=INFO), patch(
        "grobro.broker.supervisor_service._supervisor_request", api
    ):
        result = register_internal_service(confirmed=True, broker_ready=True, credentials=CREDS)
    assert result["integration_present"] is True
    assert result["discovery_announced"] is False
    assert all(call.args[0] == "GET" for call in api.call_args_list)


@pytest.mark.parametrize("confirmed,ready,creds", [(False, True, CREDS), (True, False, CREDS),
                                                   (True, True, ("wrong", "wrong"))])
def test_registration_requires_confirmation_readiness_and_matching_credentials(confirmed, ready, creds):
    with patch("grobro.broker.supervisor_service._addon_info", return_value=INFO), patch(
        "grobro.broker.supervisor_service._supervisor_request"
    ) as api:
        with pytest.raises(ValueError):
            register_internal_service(confirmed=confirmed, broker_ready=ready, credentials=creds)
        api.assert_not_called()


@pytest.mark.parametrize("mode,register", [("external", False), ("builtin", True)])
def test_connected_installation_is_recognized_without_changes(mode, register):
    from grobro.broker.auto import onboarding_status
    with patch("grobro.broker.status.snapshot", return_value={"target_connected": True, "target_mode": mode}), patch(
        "grobro.broker.auto.inspect_environment"
    ) as inspect, patch("grobro.broker.auto.save_addon_options") as save:
        assert onboarding_status() == {"mode": mode, "reason": "existing_connection_active",
                                       "can_apply": False, "can_register": register}
        inspect.assert_not_called()
        save.assert_not_called()


def test_disconnected_existing_installation_not_treated_as_new(tmp_path, monkeypatch):
    from grobro.broker.auto import onboarding_status
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config_QMN123456.json").write_text("{}")
    with patch("grobro.broker.status.snapshot", return_value={"target_connected": False}), patch(
        "grobro.broker.auto.inspect_environment", return_value=INTERNAL
    ), patch("grobro.ha.device_inventory.get_device_inventory", return_value=[]):
        assert onboarding_status()["can_apply"] is False
