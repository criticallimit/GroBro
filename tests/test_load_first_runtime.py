from unittest.mock import Mock
from grobro.ha.load_first_runtime import LoadFirstController


def prepared(now=10):
    c = LoadFirstController()
    for name, value in dict(soc=80, pv=0, output=200, mode="Load First", enabled="ON").items():
        c.observe(name, value, now)
    return c


def test_no_confirmation_wait_and_export_crossing():
    c = prepared()
    write = Mock(return_value=True)
    c.tick(100, 10, 10, write, ready=True)
    write.assert_called_once_with(298)
    c.tick(-100, 11, 11, write, ready=True)
    assert write.call_args.args == (98,)
    assert write.call_count == 2
    c.observe("output", 298, 12)
    c.tick(100, 12, 12, write, ready=True)
    c.tick(-100, 13, 13, write, ready=True)
    assert write.call_args.args == (196,)


def test_stale_disabled_wrong_mode_and_disconnect():
    for name, value in [("mode", "Battery First"), ("enabled", "OFF"), ("soc", None)]:
        c = prepared()
        c.observe(name, value, 10)
        write = Mock()
        c.tick(100, 10, 10, write, ready=True)
        write.assert_not_called()
    c = prepared()
    write = Mock()
    c.tick(100, 70, 70, write, ready=True)
    c.tick(100, 71, 71, write, ready=False)
    c.tick(100, 72, 72, write, ready=True)
    write.assert_not_called()


def test_rejected_write_can_retry():
    c = prepared()
    write = Mock(side_effect=[False, True])
    c.tick(100, 10, 10, write, ready=True)
    c.tick(100, 19, 19, write, ready=True)
    assert write.call_count == 2
    assert write.call_args.args == (298,)


def test_unchanged_slot_state_remains_usable():
    c = prepared()
    c.observe("soc", 80, 80)
    c.observe("pv", 0, 80)
    write = Mock(return_value=True)
    c.tick(100, 80, 80, write, ready=True)
    write.assert_called_once_with(298)


def test_configurable_interval_and_export_override():
    import pytest
    for interval in (5, 9, 20):
        c = prepared()
        c.interval = interval
        write = Mock(return_value=True)
        c.tick(100, 10, 10, write, ready=True)
        c.tick(100, 10, 10 + interval - 1, write, ready=True)
        assert write.call_count == 1
        c.tick(100, 10, 10 + interval, write, ready=True)
        assert write.call_count == 2
        c.tick(-100, 10 + interval + 1, 10 + interval + 1, write, ready=True)
        assert write.call_args.args == (98,)
    for invalid in (4, 21, 5.5, True):
        with pytest.raises(ValueError):
            LoadFirstController(interval=invalid)


def test_native_meter_is_independent_of_automation():
    from grobro.ha.load_first_runtime import route_meter
    from grobro.ha.meter_runtime import ExternalMeter

    for enabled in (False, True):
        meter = ExternalMeter("meter/power", "0PVPTEST")
        controller = prepared()
        send = Mock(return_value=(0, None))
        write = Mock(return_value=True)
        for now, mode in [(10, "Load First"), (12, "Smart Mode"),
                          (14, "Battery First"), (16, "Load First"),
                          (18, "Smart Mode")]:
            controller.observe("mode", mode, now)
            meter.receive(b"100", retained=False, now=now)
            route_meter(meter, controller, enabled, send, write, ready=True, now=now)
        assert send.call_count == 5
        assert all(call.args[0].values == b"\\x00\\x00\\x00\\x64\\x00\\x01"
                   for call in send.call_args_list)
        assert meter.active
        assert write.call_count == (2 if enabled else 0)


def test_native_meter_failure_does_not_change_automation():
    from grobro.ha.load_first_runtime import route_meter
    from grobro.ha.meter_runtime import ExternalMeter

    meter = ExternalMeter("meter/power", "0PVPTEST")
    meter.receive(b"100", retained=False, now=10)
    controller = prepared()
    write = Mock(return_value=True)
    route_meter(meter, controller, True, Mock(return_value=(4, None)),
                write, ready=True, now=10)
    write.assert_called_once_with(298)
