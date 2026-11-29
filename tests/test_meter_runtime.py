import struct
from unittest.mock import Mock

from grobro.ha.meter_runtime import ExternalMeter


def words(send):
    return struct.unpack(">3H", send.call_args.args[0].values)


def test_meter_rate_limit_and_keepalive():
    meter = ExternalMeter("meter/power", "0PVPTEST")
    send = Mock(return_value=(0, None))
    meter.receive(b"100", retained=False, now=10)
    meter.tick(send, ready=True, now=10)
    assert words(send) == (0, 100, 1)
    meter.receive(b"-200", retained=False, now=11)
    meter.tick(send, ready=True, now=11)
    assert send.call_count == 1
    meter.tick(send, ready=True, now=12)
    assert words(send) == (200, 0, 1)
    meter.tick(send, ready=True, now=41)
    assert send.call_count == 2
    meter.tick(send, ready=True, now=42)
    assert send.call_count == 3
    meter.tick(send, ready=True, now=71)
    assert words(send) == (0, 0, 0)
    assert not meter.active


def test_retained_and_disconnected_readings_are_not_replayed():
    meter = ExternalMeter("meter/power", "0HVRTEST")
    send = Mock(return_value=(0, None))
    meter.receive(b"200", retained=True, now=10)
    meter.tick(send, ready=True, now=10)
    send.assert_not_called()
    meter.receive(b"200", retained=False, now=11)
    meter.tick(send, ready=False, now=11)
    meter.tick(send, ready=True, now=12)
    send.assert_not_called()


def test_failed_send_and_withdrawal_are_retryable():
    meter = ExternalMeter("meter/power", "0PVPTEST", invert=True)
    send = Mock(side_effect=[(4, None), (0, None), (4, None), (0, None)])
    meter.receive(b"100", retained=False, now=10)
    meter.tick(send, ready=True, now=10)
    assert meter.pending and not meter.active
    meter.tick(send, ready=True, now=11)
    assert words(send) == (100, 0, 1)
    assert meter.active
    meter.receive(b"invalid", retained=False, now=12)
    meter.tick(send, ready=True, now=12)
    assert meter.active
    meter.tick(send, ready=True, now=13)
    assert words(send) == (0, 0, 0)
    assert not meter.active


def test_meter_rejects_reserved_topics(monkeypatch):
    monkeypatch.setenv("METER_DEVICE", "0PVPTEST")
    monkeypatch.setenv("HA_BASE_TOPIC", "homeassistant")
    for topic in ("homeassistant/status", "homeassistant/number/grobro/0PVPTEST/power/set", "meter/#"):
        monkeypatch.setenv("METER_TOPIC", topic)
        assert ExternalMeter.from_env() is None
    monkeypatch.setenv("METER_TOPIC", "meter/power")
    assert ExternalMeter.from_env().topic == "meter/power"
