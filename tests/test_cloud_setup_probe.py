"""Standalone cloud probe: no device writes or private identifiers in reports."""
import json
from unittest.mock import Mock

from grobro.cloud_setup.portal import PortalError
from tools.cloud_setup_probe import probe


def test_probe_read_only_and_anonymous():
    portal = Mock()
    portal.list_devices.return_value = [
        {"serial": "0PVPSECRET", "inverters": [{"serial": "YRPSECRET"}]},
        {"serial": "PTQSECRET", "record_kind": "inverter"},
    ]
    portal.read_endpoint.return_value = {"host": "192.168.1.99", "port": 7006}
    report = probe("SECRET_USER", "SECRET_PASSWORD", read_registers=True, portal=portal)
    assert report["login_success"] and report["discovery_success"]
    assert report["devices"][0]["model"] == "NOAH"
    assert report["devices"][0]["linked_inverters"] == ["SPH"]
    assert report["devices"][0]["register_read"] == "success"
    assert report["devices"][1]["register_read"] == "not_requested"
    assert "SECRET" not in json.dumps(report)
    assert "192.168.1.99" not in json.dumps(report)
    assert not report["writes_performed"]
    portal.read_endpoint.assert_called_once_with("0PVPSECRET")
    portal.close.assert_called_once()
    assert [call[0] for call in portal.method_calls] == ["login", "list_devices", "read_endpoint", "close"]


def test_probe_default_skips_register_reads():
    portal = Mock()
    portal.list_devices.return_value = [{"serial": "0HVRSECRET"}]
    report = probe("user", "password", portal=portal)
    assert report["devices"][0]["model"] == "NEXA"
    portal.read_endpoint.assert_not_called()


def test_probe_login_failure_is_sanitized():
    portal = Mock()
    portal.login.side_effect = PortalError("SECRET_PASSWORD")
    report = probe("user", "password", portal=portal)
    assert report["error"] == "login_failed"
    assert "SECRET" not in json.dumps(report)
    portal.list_devices.assert_not_called()
    portal.close.assert_called_once()


def test_probe_read_failure_preserves_other_devices():
    portal = Mock()
    portal.list_devices.return_value = [{"serial": "0HVRSECRET"}, {"serial": "QMNSECRET"}]
    portal.read_endpoint.side_effect = [PortalError("SECRET"), {"host": "mqtt.growatt.com", "port": 7006}]
    report = probe("user", "password", read_registers=True, portal=portal)
    assert report["discovery_success"]
    assert report["devices"][0]["register_read"] == "failed"
    assert report["devices"][1]["host_is_growatt"]
    assert "SECRET" not in json.dumps(report)
