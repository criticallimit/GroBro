"""Cloud setup must remain read-only and fail closed."""
from unittest.mock import Mock, patch

import pytest

from grobro.cloud_setup.discovery import UPSTREAM_INVERTER_PREFIXES, classify_devices, known_local_serials
from grobro.cloud_setup.endpoint import propose_endpoint
from grobro.cloud_setup.portal import GrowattPortal, PortalError
from grobro.model.device_family import DEVICE_FAMILIES


@pytest.mark.parametrize("family", DEVICE_FAMILIES, ids=lambda family: family.key)
def test_all_local_families(family):
    for prefix in family.prefixes:
        result = classify_devices([{"serial": prefix + "123456"}], [])[0]
        assert result["family"] == family.key
        assert result["status"] == "candidate"
        assert not result["write_enabled"]


@pytest.mark.parametrize("prefix,model", list(UPSTREAM_INVERTER_PREFIXES.items()))
def test_upstream_models(prefix, model):
    result = classify_devices([{"serial": prefix + "123456", "record_kind": "inverter"}], [])[0]
    assert result["display_name"] == model
    assert result["status"] == "inverter_only"
    assert not result["write_enabled"]


def test_known_child_protects_logger():
    rows = [{"serial": "VWQ123456", "inverters": [{"serial": "YRP123456"}]}]
    result = classify_devices(rows, ["yrp123456"])[0]
    assert result["status"] == "already_known"
    assert result["inverter_models"] == ["SPH"]
    assert not result["write_enabled"]


def test_unknown_logger_with_upstream_child():
    result = classify_devices([{"serial": "ZZZ123456", "inverters": [{"serial": "YRP123456"}]}], [])[0]
    assert result["status"] == "upstream_only"
    assert not result["write_enabled"]


def test_persistent_inventory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config_QMN123456.json").write_text("{}")
    with patch("grobro.cloud_setup.discovery.get_device_inventory", return_value=[{"device_id": "0PVP123456"}]), patch(
        "grobro.cloud_setup.discovery.load_battery_ui_state", return_value={"devices": [{"device_id": "0HVR123456"}]}
    ):
        assert known_local_serials() == {"QMN123456", "0PVP123456", "0HVR123456"}


def test_portal_account_scope_and_reads():
    portal = GrowattPortal()
    portal._request = Mock(side_effect=[
        {"result": 1},
        [{"id": 1}],
        {"datas": [{"sn": "QMN123456"}], "pages": 1},
        {"result": 1, "obj": {"datas": [{"sn": "YRP123456", "datalogSn": "QMN123456"},
                                        {"sn": "WPD123456"}], "pages": 1}},
        {"success": "ok", "msg": "mqtt.growatt.com"},
        {"success": "ok", "msg": "7006"},
        {"result": 1},
    ])
    with pytest.raises(PortalError):
        portal.list_devices()
    portal.login("test", "secret")
    devices = portal.list_devices()
    assert devices[0]["inverters"][0]["serial"] == "YRP123456"
    assert devices[1]["record_kind"] == "inverter"
    with pytest.raises(PortalError):
        portal.read_endpoint("WPD123456")
    assert portal.read_endpoint("QMN123456") == {"host": "mqtt.growatt.com", "port": 7006}
    assert [call.args[1]["addr"] for call in portal._request.call_args_list if call.args[0] == "/ftp.do"] == [17, 18]
    portal.close()
    with pytest.raises(PortalError):
        portal.read_endpoint("QMN123456")


def test_conflicting_logger_links():
    portal = GrowattPortal()
    portal._request = Mock(return_value={"result": 1, "obj": {"datas": [
        {"sn": "YRP123456", "datalogSn": "QMN123456", "dataLogSn": "VWQ123456"},
        {"sn": "WPD123456", "datalogSn": "UNOWNED123"},
    ]}})
    rows = portal._list_plant_inverters(1, {"QMN123456", "VWQ123456"})
    assert all(row["logger_serial"] is None for row in rows)


def test_failed_login_cannot_read():
    portal = GrowattPortal()
    portal._request = Mock(return_value={"result": 0})
    with pytest.raises(PortalError):
        portal.login("test", "secret")
    with pytest.raises(PortalError):
        portal.list_devices()


def interface(name, address, primary=False):
    return {"interface": name, "primary": primary, "ipv4": {"ready": True, "address": [address]}}


def network(*interfaces):
    return {"docker": {"address": "172.30.32.0/23"}, "interfaces": list(interfaces)}


BROKER = {"source_mode": "builtin", "source_connected": True}


def test_broker_mapping_not_container_port():
    result = propose_endpoint(network(interface("eth0", "192.168.1.4/24", True),
                                      interface("hassio", "172.30.32.1/23"),
                                      interface("wg0", "10.0.0.4/24")),
                              {"network": {"7006/tcp": 17006}}, BROKER)
    assert result["host"] == "192.168.1.4"
    assert result["port"] == 17006
    assert result["ready"]
    assert not result["device_reachability_verified"]
    assert len(result["addresses"]) == 1


@pytest.mark.parametrize("addon,broker,reason", [
    ({"network": {"7006/tcp": None}}, BROKER, "port_not_published"),
    ({}, BROKER, "port_mapping_unknown"),
    ({"network": {"7006/tcp": 7006}}, {"source_mode": "external"}, "external_broker"),
    ({"network": {"7006/tcp": 7006}}, {"source_mode": "builtin"}, "broker_not_ready"),
])
def test_broker_fail_closed(addon, broker, reason):
    result = propose_endpoint(network(interface("eth0", "192.168.1.4/24", True)), addon, broker)
    assert not result["ready"]
    assert result["reason"] == reason


def test_multiple_addresses_require_choice():
    result = propose_endpoint(network(interface("eth0", "192.168.1.4/24"),
                                      interface("wlan0", "192.168.2.4/24")),
                              {"network": {"7006/tcp": 7006}}, BROKER)
    assert result["reason"] == "address_selection_required"
    assert not result["ready"]


@pytest.fixture
def migration_inputs():
    return (
        {"serial": "0PVP123456", "family": "noah", "status": "candidate", "type_confirmed": True},
        {"host": "mqtt.growatt.com", "port": 7006},
        {"host": "192.168.1.4", "port": 7006, "ready": True},
    )


def test_migration_proposal_is_not_executable(migration_inputs):
    from grobro.cloud_setup.migration import plan_migration

    plan = plan_migration(*migration_inputs)
    assert plan["reason"] == "live_validation_required"
    assert plan["operations"] == [{"register": 17, "value": "192.168.1.4"}]
    assert not plan["allowed"]


@pytest.mark.parametrize("index,changes,reason", [
    (0, {"known_locally": True}, "not_new_supported_device"),
    (0, {"record_kind": "inverter"}, "logger_identity_requires_validation"),
    (0, {"is_gateway": True}, "logger_identity_requires_validation"),
    (0, {"family": "neo"}, "unverified_model"),
    (0, {"type_confirmed": False}, "unverified_model"),
    (0, {"inverter_lookup_failed": True}, "incomplete_inventory"),
    (1, {"host": "192.168.1.4"}, "already_target"),
    (1, {"host": "192.168.1.5"}, "existing_nonstandard_destination"),
    (1, {"port": 1883}, "non_atomic_port_change"),
    (1, {"port": None}, "readback_required"),
    (2, {"ready": False}, "broker_not_ready"),
    (2, {"host": "8.8.8.8"}, "invalid_destination"),
    (2, {"port": True}, "invalid_destination"),
])
def test_migration_blockers(migration_inputs, index, changes, reason):
    from grobro.cloud_setup.migration import plan_migration

    migration_inputs[index].update(changes)
    plan = plan_migration(*migration_inputs)
    assert plan["reason"] == reason
    assert not plan["allowed"]
    assert plan["operations"] == []


def test_portal_expired_session_no_network():
    portal = GrowattPortal()
    portal._deadline = 0
    portal._opener = Mock()
    with pytest.raises(PortalError, match="time limit"):
        portal._request("/login", {})
    portal._opener.open.assert_not_called()


def test_portal_response_size_limit():
    from unittest.mock import MagicMock

    portal = GrowattPortal()
    response = MagicMock()
    response.__enter__.return_value = response
    response.read1.side_effect = [b"1234", b"5"]
    portal._opener = Mock()
    portal._opener.open.return_value = response
    with patch("grobro.cloud_setup.portal.MAX_RESPONSE", 4):
        with pytest.raises(PortalError, match="too large"):
            portal._request("/login", {})


def test_portal_timeout_sanitized():
    portal = GrowattPortal()
    portal._opener = Mock()
    portal._opener.open.side_effect = TimeoutError("sensitive details")
    with pytest.raises(PortalError, match="^Growatt portal request failed$"):
        portal._request("/login", {})


def test_diagnostic_report_excludes_sensitive_fields():
    import json
    from grobro.cloud_setup.report import build_report

    device = {
        "serial": "SECRET_SERIAL", "username": "SECRET_USER", "password": "SECRET_PASS",
        "cookie": "SECRET_COOKIE", "firmware": "SECRET_FIRMWARE",
        "display_name": "NOAH", "family": "noah", "status": "candidate",
        "inverters": [{"serial": "SECRET_CHILD", "logger_serial": "SECRET_SERIAL"}],
        "inverter_models": ["SPH", "SECRET_MODEL"],
        "endpoint": {"host": "192.168.123.45", "port": 7006},
        "migration": {"reason": "live_validation_required", "target": {"host": "10.1.2.3"}},
    }
    broker = {"host": "10.1.2.3", "port": 7006, "ready": True,
              "reason": "confirmation_required", "addresses": ["10.1.2.3"]}
    report = build_report([device], broker, read_endpoints=True)
    raw = json.dumps(report)
    for forbidden in ("SECRET_", "192.168.123.45", "10.1.2.3"):
        assert forbidden not in raw
    assert report["devices"][0]["model"] == "NOAH"
    assert report["devices"][0]["inverter_models"] == ["SPH", "unknown"]
    assert report["devices"][0]["endpoint_read"]
    assert report["devices"][0]["port"] == 7006
    assert not report["writes_performed"]


def test_diagnostic_report_rejects_untrusted_enum_values():
    import json
    from grobro.cloud_setup.report import build_report

    device = {
        "display_name": "SECRET", "family": "SECRET", "status": "SECRET",
        "endpoint": {"host": "SECRET", "port": "SECRET"},
        "migration": {"reason": "SECRET"},
    }
    report = build_report([device], {"reason": "SECRET", "port": True})
    assert "SECRET" not in json.dumps(report)
    assert report["devices"][0]["model"] == "unknown"
    assert report["devices"][0]["port"] is None
    assert report["broker"]["port"] is None


def test_diagnostic_report_preserves_read_failure():
    from grobro.cloud_setup.report import build_report

    report = build_report([{"endpoint_error": "read_failed", "inverter_lookup_failed": True}],
                          {"reason": "port_not_published"}, read_endpoints=True)
    assert report["read_endpoints_requested"]
    assert report["devices"][0]["endpoint_read_failed"]
    assert not report["devices"][0]["endpoint_read"]
    assert report["devices"][0]["inverter_lookup_failed"]
    assert report["broker"]["reason"] == "port_not_published"


@pytest.mark.parametrize("host,serial,confirmed", [
    ("8.8.8.8", "0PVP123456", True),
    ("mqtt.growatt.com", "0PVP123456", True),
    ("192.168.1.10", "UNOWNED123", True),
    ("192.168.1.10", "0PVP123456", False),
])
def test_portal_endpoint_write_rejects_untrusted_inputs(host, serial, confirmed):
    portal = GrowattPortal()
    portal._authenticated = True
    portal._owned = {"0PVP123456"}
    portal._request = Mock()
    with pytest.raises(PortalError):
        portal.write_lan_endpoint_once(serial, host, confirmed=confirmed)
    portal._request.assert_not_called()


def test_portal_endpoint_write_protocol():
    portal = GrowattPortal()
    portal._authenticated = True
    portal._owned = {"0PVP123456"}
    portal._request = Mock(return_value={"success": "ok"})
    assert portal.write_lan_endpoint_once("0PVP123456", "192.168.1.10", confirmed=True)
    portal._request.assert_called_once_with("/ftp.do", {
        "action": "setDatalogParam", "dataLogSn": "0PVP123456",
        "paramType": 0, "param_1": 17, "param_2": "192.168.1.10",
    })
