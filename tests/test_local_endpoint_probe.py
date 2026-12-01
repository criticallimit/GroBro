"""Local endpoint read-only verification and fail-closed regression tests."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from grobro.cloud_setup import local_endpoint_probe as probe
from grobro.broker.transport import BuiltinTransport

SERIAL = "0PVP123456"
PLAN = {"serial": SERIAL, "target": {"host": "192.168.1.10", "port": 7006}}


@pytest.fixture
def env():
    transport = object.__new__(BuiltinTransport)
    info = {"connected": True, "connected_since": 1, "logins": 1}
    transport.broker = SimpleNamespace(device_info=lambda: {SERIAL: dict(info)})
    source = SimpleNamespace(_client=transport, config_reads_ready=lambda: True,
                             send_config_read_message=Mock(), send_config_message=Mock())
    return source, info


@pytest.mark.parametrize("host,port,expected,reason", [
    ("192.168.1.10", "7006", True, "target_observed"),
    ("192.168.1.11", "7006", False, "endpoint_mismatch"),
    ("192.168.1.10", "1883", False, "endpoint_mismatch"),
    ("192.168.1.10", "invalid", False, "invalid_port"),
])
def test_local_readback(env, host, port, expected, reason):
    source, info = env
    def read(serial, register):
        probe.note_config_reply("0PVP999999", register, "foreign")
        probe.note_config_reply(serial, 7, "ignored")
        probe.note_config_reply(serial, register, host if register == 17 else port)
        return (0, 1)
    source.send_config_read_message.side_effect = read
    result = probe.verify_local_endpoint(source, PLAN)
    assert result["endpoint_matches_target"] is expected
    assert result["reason"] == reason
    assert result["write_allowed"] is False
    assert [call.args for call in source.send_config_read_message.call_args_list] == [(SERIAL, 17), (SERIAL, 18)]
    source.send_config_message.assert_not_called()


def test_timeout_and_rejected_dispatch(env):
    source, info = env
    source.send_config_read_message.return_value = (1, 0)
    assert probe.verify_local_endpoint(source, PLAN)["reason"] == "read_rejected"
    source.send_config_read_message.return_value = (0, 1)
    assert probe.verify_local_endpoint(source, PLAN, timeout=0.01)["reason"] == "read_timeout"
    source.send_config_message.assert_not_called()


def test_reconnection_invalidates_observation(env):
    source, info = env
    def read(serial, register):
        probe.note_config_reply(serial, register, "192.168.1.10")
        info["logins"] += 1
        return (0, 1)
    source.send_config_read_message.side_effect = read
    with pytest.raises(ValueError, match="connection changed"):
        probe.verify_local_endpoint(source, PLAN)
    source.send_config_message.assert_not_called()


def test_offline_never_dispatches(env):
    source, info = env
    info["connected"] = False
    with pytest.raises(ValueError, match="not connected"):
        probe.verify_local_endpoint(source, PLAN)
    source.send_config_read_message.assert_not_called()
    source.send_config_message.assert_not_called()


def test_external_transport_never_dispatches(env):
    source, info = env
    source._client = object()
    with pytest.raises(ValueError, match="local device broker"):
        probe.verify_local_endpoint(source, PLAN)
    source.send_config_read_message.assert_not_called()


def test_observation_rejects_concurrent_and_clears_after_exit():
    with probe._observe(SERIAL, 17) as item:
        with pytest.raises(RuntimeError):
            with probe._observe(SERIAL, 18):
                pass
        probe.note_config_reply(SERIAL, 18, 7006)
        assert not item["event"].is_set()
    with probe._observe(SERIAL, 18) as item:
        assert not item["event"].is_set()
