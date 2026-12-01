"""Read-only isolation and HTTP route regression tests for diagnostics build."""
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from grobro.cloud_setup import diagnostic_ingress as diag
from grobro.cloud_setup.portal import PortalError


ROOT = Path(__file__).resolve().parents[1]


def test_separate_addon_has_no_production_permissions():
    config = (ROOT / "config.yaml").read_text()
    assert 'slug: "grobro_broker_diagnostics"' in config
    assert "boot: manual" in config
    for forbidden in ("hassio_api:", "homeassistant_api:", "services:",
                      "discovery:", "map:", "ports:", "host_network:"):
        assert not any(line.startswith(forbidden) for line in config.splitlines())
    script = (ROOT / "run.sh").read_text()
    assert "exec python -m grobro.cloud_setup.diagnostic_ingress" in script
    assert "grobro.ha_bridge" not in script
    assert "/share" not in script and "/data/GroBro" not in script


@pytest.fixture
def portal(monkeypatch):
    client = Mock()
    client.list_devices.return_value = [
        {"serial": "0PVP123456", "device_type": "61", "firmware": "SECRET_FW"},
        {"serial": "QMN123456", "record_kind": "inverter"},
        {"serial": "RAQ123456"},
    ]
    client.read_endpoint.return_value = {"host": "192.168.1.25", "port": 7006}
    @contextmanager
    def session(username, password):
        yield client
    monkeypatch.setattr(diag, "portal_session", session)
    return client


def test_read_only_report_excludes_secrets_and_unsupported_loggers(portal):
    result = diag.diagnose("SECRET_USER", "SECRET_PASS", read_endpoints=True)
    portal.read_endpoint.assert_called_once_with("0PVP123456")
    assert result["writes_performed"] is False
    assert [call[0] for call in portal.method_calls] == ["list_devices", "read_endpoint"]
    report = result["report"]
    assert report["isolated_diagnostics"] is True
    assert all(row["status"] == "not_assessed" for row in report["devices"])
    raw = json.dumps(report)
    for forbidden in ("SECRET_", "0PVP123456", "192.168.1.25", "RAQ123456", "QMN123456"):
        assert forbidden not in raw


def test_discovery_only_no_register_reads(portal):
    result = diag.diagnose("user", "password")
    portal.read_endpoint.assert_not_called()
    assert result["writes_performed"] is False


def test_read_failure_retains_account_inventory(portal):
    portal.read_endpoint.side_effect = PortalError("private")
    result = diag.diagnose("user", "password", read_endpoints=True)
    assert len(result["devices"]) == 3
    assert any(row["endpoint_read_failed"] for row in result["report"]["devices"])
    assert "private" not in json.dumps(result)


def handler(path, *, trusted=True, header="diagnose", payload=None):
    item = object.__new__(diag.DiagnosticHandler)
    item.path = path
    item.headers = Mock()
    item.headers.get.return_value = header
    item.headers.get_content_type.return_value = "application/json"
    item._reject_untrusted_client = Mock(return_value=not trusted)
    item._read_json_body = Mock(return_value=payload)
    item._send_json = Mock()
    item._send_body = Mock()
    item.send_error = Mock()
    return item


@pytest.mark.parametrize("route", [
    "api/config", "api/assignments", "api/debug-clear", "api/broker-auto/apply",
    "api/source-transition/activate", "api/broker-migration/activate",
    "api/cloud-setup/prepare", "api/cloud-setup/local-check", "api/cloud-setup/discover",
])
def test_mutating_and_production_routes_unreachable(route):
    item = handler("/ingress/" + route)
    with patch.object(diag, "diagnose") as diagnose:
        item.do_POST()
        diagnose.assert_not_called()
    assert item.send_error.call_args.args[0] == 404
    item._read_json_body.assert_not_called()


def test_untrusted_client_cannot_invoke_diagnostic():
    item = handler("/api/diagnose", trusted=False)
    item.do_POST()
    item._read_json_body.assert_not_called()


def test_missing_header_blocked():
    item = handler("/api/diagnose", header="wrong")
    item.do_POST()
    assert item._send_json.call_args.args[1] == 400
    item._read_json_body.assert_not_called()


def test_valid_diagnostic_route():
    item = handler("/api/diagnose", payload={"username": "u", "password": "p", "read_endpoints": True})
    with patch.object(diag, "diagnose", return_value={"writes_performed": False}) as diagnose:
        item.do_POST()
        diagnose.assert_called_once_with("u", "p", read_endpoints=True)
    assert item._send_json.call_args.args[0] == {"writes_performed": False}
