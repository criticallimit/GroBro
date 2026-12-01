import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from grobro.grobro import client as client_module
from grobro.grobro import noah_traffic_debug as traffic


@pytest.mark.parametrize("rc", [0, 4])
@pytest.mark.parametrize("enabled", [True, False])
def test_cloud_publish_capture_is_passive(monkeypatch, rc, enabled):
    instance = object.__new__(client_module.Client)
    broker = MagicMock()
    broker.publish.return_value = SimpleNamespace(rc=rc, mid=42)
    monkeypatch.setattr(instance, "_Client__connect_to_growatt_server", lambda device_id: broker)
    monkeypatch.setattr(client_module, "NOAH_TRAFFIC_CAPTURE_ENABLED", enabled)
    capture = MagicMock()
    monkeypatch.setattr(client_module, "capture_noah_mqtt_traffic", capture)
    monkeypatch.setattr(client_module.parser, "unscramble", lambda payload: b"decoded")
    sent = MagicMock()
    monkeypatch.setattr(client_module.cloud_status, "sent", sent)
    instance._Client__publish_to_growatt_server("0PVPTEST", "c/33/0PVPTEST", b"raw", 1, False)
    broker.publish.assert_called_once_with("c/33/0PVPTEST", payload=b"raw", qos=1, retain=False)
    assert sent.call_count == int(rc == 0)
    assert capture.call_count == int(enabled)
    if enabled:
        assert capture.call_args.kwargs["direction"] == "grobro_to_cloud"
        assert capture.call_args.kwargs["publish_rc"] == rc
        assert capture.call_args.kwargs["publish_mid"] == 42
        assert capture.call_args.kwargs["payload"] == b"raw"


def test_diagnostic_failure_does_not_repeat_cloud_publish(monkeypatch):
    instance = object.__new__(client_module.Client)
    broker = MagicMock()
    broker.publish.return_value = SimpleNamespace(rc=0, mid=42)
    monkeypatch.setattr(instance, "_Client__connect_to_growatt_server", lambda device_id: broker)
    monkeypatch.setattr(client_module, "NOAH_TRAFFIC_CAPTURE_ENABLED", True)
    monkeypatch.setattr(client_module, "capture_noah_mqtt_traffic", MagicMock(side_effect=RuntimeError("test")))
    monkeypatch.setattr(client_module.parser, "unscramble", lambda payload: b"decoded")
    monkeypatch.setattr(client_module.cloud_status, "sent", MagicMock())
    instance._Client__publish_to_growatt_server("0PVPTEST", "c/33/0PVPTEST", b"raw", 0, False)
    broker.publish.assert_called_once()


@pytest.mark.parametrize("rc, status", [(0, "accepted_by_client"), (4, "rejected_by_client"), (None, "unknown")])
def test_outbound_record_status(tmp_path, monkeypatch, rc, status):
    monkeypatch.setattr(traffic, "REGISTER_DEBUG", True)
    monkeypatch.setattr(traffic, "REGISTER_DEBUG_DIR", str(tmp_path))
    traffic.capture_noah_mqtt_traffic(device_id="0PVPTEST", direction="grobro_to_cloud", topic="c/33/0PVPTEST", payload=b"raw", publish_rc=rc, publish_mid=42)
    row = json.loads((tmp_path / "noah_mqtt_traffic.jsonl").read_text())
    assert row["publish_status"] == status
    assert row["publish_mid"] == 42
