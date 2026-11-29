"""Pure NOAH Load First power regulation, independent of transport."""
from __future__ import annotations

import math


def calculate_power(grid, output, soc, pv, *, only_pv=False, maximum=800):
    """Return a new integer watt setpoint, or None when no write is needed.

    Positive grid power means import; negative means export.
    Invalid measurements must never be treated as zero.
    """
    values = (grid, output, soc, pv, maximum)
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           or not math.isfinite(v) for v in values):
        return None
    if not 0 <= soc <= 100 or not 0 <= output <= 800 or pv < 0 or not 0 <= maximum <= 800:
        return None
    grid, output, soc, pv, maximum = map(int, values)
    if 0 <= grid <= 2:
        return None

    base = next((limit for threshold, limit in (
        (20, 100), (30, 150), (40, 200), (50, 300),
        (60, 400), (70, 500), (80, 600), (101, 800)
    ) if soc < threshold), 800)
    standard = min(int(base * 1.5) if pv - 50 > base else base, maximum)
    target = grid + output - 2
    if only_pv:
        target = min(target, max(pv - 20, 0))
    target = max(0, min(target, standard))
    if target == output:
        return None
    if not (grid < 0 and output > target) and abs(target - output) < 2:
        return None
    return target
