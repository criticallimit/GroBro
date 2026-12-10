"""Regression coverage for selective upstream stability improvements."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from collections import deque

from grobro.ha.client import Client
from grobro.ha.time_sync_runtime import observe_clock_telemetry, sync_supported_clocks
from grobro.model.mqtt_config import MQTTConfig

NEO = "QMN000ABC1D2E3FG"
NOAH = "0PVP0000TEST0001"


def test_neo_clock_sync_once_per_wake():
    client = SimpleNamespace(on_config_command=Mock(return_value=None), _config_cache={})
    with patch("grobro.ha.time_sync_runtime.time.monotonic", side_effect=[100, 110, 1100]):
        observe_clock_telemetry(client, NEO)
        observe_clock_telemetry(client, NEO)
        observe_clock_telemetry(client, NEO)
    assert client.on_config_command.call_count == 2


def test_scheduled_clock_sync_skips_sleeping_devices():
    client = SimpleNamespace(
        on_config_command=Mock(return_value=None),
        _config_cache={NEO: None, NOAH: None},
        _device_last_seen={NOAH: 995},
    )
    with patch("grobro.ha.time_sync_runtime.time.monotonic", return_value=1000):
        assert sync_supported_clocks(client, datetime(2026, 12, 10, 12)) == 1
    client.on_config_command.assert_called_once_with(NOAH, 31, "2026-12-10 12:00:00")


def test_wake_clock_retry_after_broker_unready():
    client = SimpleNamespace(
        on_config_command=Mock(return_value=None),
        config_reads_ready=Mock(side_effect=[False, True]),
        _config_cache={},
    )
    with patch("grobro.ha.time_sync_runtime.time.monotonic", side_effect=[100, 110]):
        observe_clock_telemetry(client, NEO)
        observe_clock_telemetry(client, NEO)
    client.on_config_command.assert_called_once()


def test_inactive_device_aborts_config_reads_but_wifi_timeout_does_not():
    with patch("grobro.ha.client.mqtt.Client"), patch("grobro.ha.client.os.listdir", return_value=[]):
        client = Client(MQTTConfig(host="localhost", port=1883))
    with patch.object(client, "_Client__kickoff_next_config_read") as next_read:
        client._config_read_inflight[NEO] = 76
        client._config_read_queues[NEO] = deque([19, 20])
        client._Client__config_read_timeout(NEO, 76)
        next_read.assert_called_once_with(NEO)
        client._config_read_inflight[NEO] = 19
        client._read_all_active.add(NEO)
        client._config_refresh_started.add(NEO)
        client._Client__config_read_timeout(NEO, 19)
        assert NEO not in client._config_read_queues
        assert NEO not in client._read_all_active
        assert NEO not in client._config_refresh_started
        assert next_read.call_count == 1
