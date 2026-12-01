from unittest.mock import Mock
import pytest
from grobro.broker.transport import BuiltinTransport
from grobro.grobro.builder import build_config_write_packet
from grobro.cloud_setup import local_recovery as recovery


@pytest.mark.parametrize("match", [True, False])
def test_preflight_never_writes(monkeypatch, match):
    source = Mock()
    plan = {"serial": "0PVP123456"}
    read = Mock(return_value=plan)
    verify = Mock(return_value={"endpoint_matches_target": match, "reason": "test"})
    monkeypatch.setattr(recovery, "read_recovery_plan", read)
    monkeypatch.setattr(recovery, "verify_local_endpoint", verify)
    result = recovery.prepare_local_recovery(source, plan["serial"], confirmed=True)
    assert result["prepared"] is match
    assert result["write_allowed"] is False
    assert result["writes_performed"] is False
    assert result["recovery_verified"] is False
    verify.assert_called_once_with(source, plan)
    source.send_config_message.assert_not_called()


def test_no_confirmation_no_read(monkeypatch):
    read = Mock()
    monkeypatch.setattr(recovery, "read_recovery_plan", read)
    with pytest.raises(ValueError):
        recovery.prepare_local_recovery(Mock(), "0PVP123456")
    read.assert_not_called()


@pytest.mark.parametrize("accepted,evidence,stage", [
    (False, None, "dispatch_unconfirmed"),
    (True, None, "awaiting_original_endpoint"),
    (True, {"serial": "wrong", "fresh_connection": True, "fresh_readback": True,
            "endpoint": {"host": "mqtt.growatt.com", "port": 7006}}, "original_endpoint_unconfirmed"),
    (True, {"serial": "0PVP123456", "fresh_connection": False, "fresh_readback": True,
            "endpoint": {"host": "mqtt.growatt.com", "port": 7006}}, "original_endpoint_unconfirmed"),
    (True, {"serial": "0PVP123456", "fresh_connection": True, "fresh_readback": False,
            "endpoint": {"host": "mqtt.growatt.com", "port": 7006}}, "original_endpoint_unconfirmed"),
    (True, {"serial": "0PVP123456", "fresh_connection": True, "fresh_readback": True,
            "endpoint": {"host": "mqtt.growatt.com", "port": 1883}}, "original_endpoint_unconfirmed"),
    (True, {"serial": "0PVP123456", "fresh_connection": True, "fresh_readback": True,
            "endpoint": {"host": "mqtt.growatt.com", "port": 7006}}, "matching_recovery_evidence"),
])
def test_recovery_evidence_never_authorizes_writes(accepted, evidence, stage):
    plan = {"serial": "0PVP123456", "previous": {"host": "mqtt.growatt.com", "port": 7006}}
    result = recovery.evaluate_recovery_result(plan, dispatch_accepted=accepted,
                                               original_endpoint_observation=evidence)
    assert result["stage"] == stage
    assert result["recovery_verified"] is False
    assert result["retry_allowed"] is False
    assert result["write_allowed"] is False


@pytest.fixture
def saved_endpoint(tmp_path):
    import json
    serial = "0PVP123456"
    record = {"schema": 1, "serial": serial, "family": "noah",
              "previous": {"host": "mqtt.growatt.com", "port": 7006},
              "target": {"host": "192.168.1.10", "port": 7006}}
    (tmp_path / (serial + ".json")).write_text(json.dumps(record))
    return serial, tmp_path


@pytest.mark.parametrize("match,confirmed", [(False, True), (True, False)])
def test_recovery_requires_readback_and_confirmation(monkeypatch, saved_endpoint, match, confirmed):
    serial, directory = saved_endpoint
    source = Mock()
    monkeypatch.setattr(recovery, "verify_local_endpoint", Mock(return_value={"endpoint_matches_target": match}))
    with pytest.raises(ValueError):
        recovery.execute_local_recovery(source, serial, confirmed=confirmed, directory=directory)
    source.send_config_message.assert_not_called()
    assert not list(directory.glob("*.attempt"))


@pytest.mark.parametrize("answer,stage", [(True, "awaiting_original_endpoint"),
                                          (False, "dispatch_unconfirmed"),
                                          (RuntimeError("timeout"), "dispatch_unconfirmed")])
def test_one_shot_recovery_uses_saved_original_endpoint(monkeypatch, saved_endpoint, answer, stage):
    serial, directory = saved_endpoint
    source = Mock()
    source._client = object.__new__(BuiltinTransport)
    source._client.broker = Mock()
    identity = (123.0, 1)
    monkeypatch.setattr(recovery, "verify_local_endpoint", Mock(return_value={"endpoint_matches_target": True, "connection_identity": identity}))
    def dispatch(topic, packet, connection):
        assert (directory / (serial + ".recovery.attempt")).is_file()
        assert (topic, packet, connection) == (f"s/33/{serial}", build_config_write_packet(serial, 17, "mqtt.growatt.com"), identity)
        if isinstance(answer, Exception):
            raise answer
        return answer
    source._client.broker.publish_to_session.side_effect = dispatch
    result = recovery.execute_local_recovery(source, serial, confirmed=True, directory=directory)
    assert result["stage"] == stage
    assert result["write_attempted"] is True
    assert result["recovery_verified"] is False
    assert result["retry_allowed"] is False
    with pytest.raises(FileExistsError):
        recovery.execute_local_recovery(source, serial, confirmed=True, directory=directory)
    source._client.broker.publish_to_session.assert_called_once()
    source.send_config_message.assert_not_called()
