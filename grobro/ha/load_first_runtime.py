"""Stateful NOAH Load First controller; callers serialize access."""
from dataclasses import dataclass, field
from grobro.ha.load_first import calculate_power


@dataclass
class LoadFirstController:
    only_pv: bool = False
    maximum: int = 800
    readings: dict = field(default_factory=dict)
    last_check: float | None = None
    last_grid: int | None = None
    awaiting: tuple | None = None

    def observe(self, name, value, now):
        if name not in ("soc", "pv", "output", "mode", "enabled"):
            return
        self.readings[name] = (value, now)
        if name == "output" and self.awaiting is not None:
            target, sent = self.awaiting
            if now > sent and value == target:
                self.awaiting = None

    def reset(self):
        self.readings.clear()
        self.last_check = None
        self.last_grid = None
        self.awaiting = None

    def tick(self, grid, received, now, write, *, ready):
        if not ready:
            self.reset()
            return
        if grid is None or not 0 <= now - received < 60:
            self.last_grid = None
            return
        crossing = grid < 0 and (self.last_grid is None or self.last_grid >= 0)
        self.last_grid = grid
        if self.last_check is not None and now - self.last_check < 9 and not crossing:
            return
        self.last_check = now
        if self.awaiting is not None:
            return
        values = {}
        for name in ("soc", "pv", "output", "mode", "enabled"):
            item = self.readings.get(name)
            if item is None or not 0 <= now - item[1] < 60:
                return
            values[name] = item[0]
        if values["mode"] not in ("Load First", 0, "0") or values["enabled"] not in ("ON", "on", 1, "1"):
            return
        target = calculate_power(grid, values["output"], values["soc"], values["pv"],
                                 only_pv=self.only_pv, maximum=self.maximum)
        if target is not None and write(target):
            self.awaiting = (target, now)
