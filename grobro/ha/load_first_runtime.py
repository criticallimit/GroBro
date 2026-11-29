"""Stateful NOAH Load First controller; callers serialize access."""
from dataclasses import dataclass, field
from grobro.ha.load_first import calculate_power


@dataclass
class LoadFirstController:
    only_pv: bool = False
    maximum: int = 800
    interval: int = 9
    readings: dict = field(default_factory=dict)
    last_check: float | None = None
    last_grid: int | None = None

    def __post_init__(self):
        if type(self.interval) is not int or not 5 <= self.interval <= 20:
            raise ValueError('Load First interval must be 5–20 seconds')

    def observe(self, name, value, now):
        if name not in ("soc", "pv", "output", "mode", "enabled"):
            return
        self.readings[name] = (value, now)

    def uses_load_first(self):
        mode = self.readings.get("mode")
        return mode is not None and mode[0] in ("Load First", 0, "0")

    def reset_schedule(self):
        self.last_check = None
        self.last_grid = None

    def reset(self):
        self.readings.clear()
        self.reset_schedule()

    def tick(self, grid, received, now, write, *, ready):
        if not ready:
            self.reset()
            return
        if grid is None or not 0 <= now - received < 60:
            self.last_grid = None
            return
        crossing = grid < 0 and (self.last_grid is None or self.last_grid >= 0)
        self.last_grid = grid
        if self.last_check is not None and now - self.last_check < self.interval and not crossing:
            return
        self.last_check = now
        values = {}
        for name in ("soc", "pv", "output", "mode", "enabled"):
            item = self.readings.get(name)
            if item is None or (name in ('soc', 'pv') and not 0 <= now - item[1] < 60):
                return
            values[name] = item[0]
        if values["mode"] not in ("Load First", 0, "0") or values["enabled"] not in ("ON", "on", 1, "1"):
            return
        target = calculate_power(grid, values["output"], values["soc"], values["pv"],
                                 only_pv=self.only_pv, maximum=self.maximum)
        if target is not None:
            write(target)


def route_meter(meter, controller, enabled, send, write, *, ready, now):
    """Use exactly one control path, selected by the reported slot mode."""
    from grobro.ha.meter_protocol import make_meter_reading_command
    from grobro.model.mqtt_config import publish_succeeded

    if not ready:
        if controller is not None:
            controller.reset()
        meter.tick(send, ready=False, now=now)
        return
    if controller is None or not enabled or not controller.uses_load_first():
        if controller is not None:
            controller.reset_schedule()
        meter.tick(send, ready=True, now=now)
        return
    if meter.active:
        if not publish_succeeded(send(make_meter_reading_command(meter.device, None))):
            return
        meter.active = False
        meter.sent = None
        meter.pending = True
    controller.tick(meter.watts, meter.received, now, write, ready=True)
