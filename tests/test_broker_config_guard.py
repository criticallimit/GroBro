"""Ensure generic configuration saves cannot bypass broker migration checks."""
from unittest.mock import patch
import pytest
from grobro.ha.supervisor_config import save_addon_options, SupervisorConfigError


@pytest.mark.parametrize("key", ["DEVICE_BROKER", "HA_BROKER"])
@pytest.mark.parametrize("current,target", [("external", "builtin"), ("builtin", "external")])
def test_generic_save_rejects_broker_mode_changes(key, current, target):
    options = {key: current, "HA_BROKER_USER": "test", "HA_BROKER_PASS": "test"}
    with patch("grobro.ha.supervisor_config._addon_info", return_value={"options": options}), patch("grobro.ha.supervisor_config._supervisor_request") as request:
        with pytest.raises(SupervisorConfigError, match="dedicated broker"):
            save_addon_options({key: target}, allow_mode_transition=False)
        request.assert_not_called()


def test_generic_save_defaults_to_external_for_legacy_options():
    with patch("grobro.ha.supervisor_config._addon_info", return_value={"options": {}}), patch("grobro.ha.supervisor_config._supervisor_request") as request:
        with pytest.raises(SupervisorConfigError, match="dedicated broker"):
            save_addon_options({"DEVICE_BROKER": "builtin"}, allow_mode_transition=False)
        request.assert_not_called()


def test_generic_save_preserves_ordinary_settings():
    options = {"DEVICE_BROKER": "external", "HA_BROKER": "external", "TARGET_MQTT_HOST": "broker.local"}
    with patch("grobro.ha.supervisor_config._addon_info", return_value={"options": options}), patch("grobro.ha.supervisor_config._supervisor_request") as request:
        result = save_addon_options({"DEVICE_BROKER": "external", "LOG_LEVEL": "INFO"}, allow_mode_transition=False)
        assert result == {**options, "LOG_LEVEL": "INFO"}
        request.assert_called_once_with("POST", "/addons/self/options", {"options": result})


def test_dedicated_migration_can_still_save_mode():
    options = {"DEVICE_BROKER": "external", "HA_BROKER": "external"}
    with patch("grobro.ha.supervisor_config._addon_info", return_value={"options": options}), patch("grobro.ha.supervisor_config._supervisor_request") as request:
        result = save_addon_options({"DEVICE_BROKER": "builtin", "DEVICE_BROKER_ALLOW": "0PVP123456"})
        assert result["DEVICE_BROKER"] == "builtin"
        request.assert_called_once()
