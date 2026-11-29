from unittest.mock import MagicMock, patch

from grobro import ha, model


def test_periodic_read_all_disabled_by_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("READ_ALL_INTERVAL", raising=False)
    with patch("paho.mqtt.client.Client"):
        client = ha.Client(model.MQTTConfig(host="localhost", port=1883))
    try:
        with patch("grobro.ha.timer_runtime.daemon_timer") as timer:
            client._Client__schedule_periodic_read_all()
            timer.assert_not_called()
    finally:
        client.stop()


def test_periodic_read_all_skips_offline_busy_and_gateway(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with patch("paho.mqtt.client.Client"):
        client = ha.Client(model.MQTTConfig(host="localhost", port=1883))
    client.config_reads_ready = MagicMock(return_value=True)
    client._device_last_seen = dict.fromkeys(("0PVPTEST", "0HVRTEST", "QMNTEST", "RAQTEST"), 1)
    client._config_read_inflight["QMNTEST"] = 4
    try:
        with patch.object(client, "_Client__has_recent_device_activity", side_effect=lambda device: device != "0HVRTEST"), patch.object(client, "_Client__request_read_all") as request, patch.object(client, "_Client__schedule_periodic_read_all") as schedule:
            client._Client__periodic_read_all()
            request.assert_called_once()
            assert request.call_args.args[0] == "0PVPTEST"
            schedule.assert_called_once()
    finally:
        client.stop()


def test_periodic_timer_is_cancelled_on_stop(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("READ_ALL_INTERVAL", "300")
    with patch("paho.mqtt.client.Client"):
        client = ha.Client(model.MQTTConfig(host="localhost", port=1883))
    with patch("grobro.ha.timer_runtime.daemon_timer") as timer:
        client._Client__schedule_periodic_read_all()
        client._Client__schedule_periodic_read_all()
        timer.assert_called_once_with(300, client._Client__periodic_read_all)
        client.stop()
        timer.return_value.cancel.assert_called_once()
        assert client._periodic_read_all_timer is None
