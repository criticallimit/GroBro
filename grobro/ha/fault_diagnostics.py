"""Passive fault diagnostics; never send device commands or alter HA states.

SPF tables adapted from Robert Zaage's GroBro v3.6.2, grobro/model/growatt_codes.py, based on Growatt OffGrid Modbus
Protocol V0.26. Other families use raw codes where no verified mapping exists.
"""
import logging

from grobro.model.device_family import get_device_family

LOG = logging.getLogger(__name__)

SPF_FAULT_TEXTS: dict[int, str] = {
    1: "Fan lock",
    2: "Over temperature",
    3: "Battery voltage high",
    4: "Battery voltage low",
    5: "Output short circuit",
    6: "Output voltage high",
    7: "Overload",
    8: "Bus voltage high",
    9: "Bus soft start failed",
    11: "Main relay failed",
    51: "Over current",
    52: "Bus voltage low",
    53: "Inverter soft start failed",
    56: "IGBT over current",
    58: "Output voltage low",
    60: "Negative power",
    61: "PV voltage high",
    62: "Internal communication error",
    80: "CAN communication failed",
    81: "Host lost",
}

SPF_WARNING_BITS: dict[int, str] = {
    0: "Fan lock",
    1: "Battery overcharged",
    2: "Battery voltage low",
    3: "Overload",
    4: "Output power derating",
    5: "Solar stopped, battery low",
    6: "Solar stopped, PV voltage high",
    7: "Solar stopped, overload",
    8: "Parallel grid input different",
    9: "Parallel grid phase error",
    10: "Parallel output phase loss",
    11: "Over temperature",
    12: "Buck current high",
    13: "Battery disconnected",
    14: "BMS communication error",
    15: "PV power insufficient",
}

SPF_WARNING_BITS_HIGH: dict[int, str] = {
    0: "No battery, parallel disabled",
    1: "Parallel version different",
    3: "Parallel capacity different",
    4: "Host lost",
    5: "BMS cell over voltage",
    6: "BMS total over voltage",
    7: "BMS discharge over current",
    8: "BMS charge over current",
    9: "BMS over temperature",
    10: "Battery voltage inconsistent",
}


def _code(value):
    """Only accept unsigned, integral 16-bit register values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0 <= value <= 65535 or value != int(value):
        return None
    return int(value)


def describe_fault(family: str, key: str, code: int) -> str:
    if family == "spf":
        if key == "Fault_code":
            return SPF_FAULT_TEXTS.get(code, f"Unknown fault code {code}")
        table = SPF_WARNING_BITS if key == "Warning_code" else SPF_WARNING_BITS_HIGH
        texts = [table.get(bit, f"Unknown bit {bit}") for bit in range(16) if code & (1 << bit)]
        return "; ".join(texts)
    return f"Raw code {code}"


def observe_fault_codes(client, device_id: str, payload: dict) -> None:
    """Log changes only, and never interpret absent registers as cleared."""
    family = get_device_family(device_id)
    if family is None or family.is_gateway:
        return
    if family.key == "spf":
        keys = ("Fault_code", "Warning_code", "Fault_value")
    elif family.key in ("neo", "min_xh2", "mod"):
        keys = ("Fault_code", "Warning_code")
    elif family.key == "nexa":
        keys = ("internalFaults", "gridFaults", "outputFaults")
    else:
        return
    cache = getattr(client, "_fault_log_state", None)
    if cache is None:
        cache = client._fault_log_state = {}
    for key in keys:
        if key not in family.registers.input_registers:
            continue
        code = _code(payload.get(key))
        if code is None:
            continue
        identity = (device_id, key)
        previous = cache.get(identity)
        if previous == code:
            continue
        cache[identity] = code
        if code:
            LOG.warning("%s %s: %s = %s (%s)", family.display_name, device_id, key, code,
                        describe_fault(family.key, key, code))
        elif previous:
            LOG.info("%s %s: %s cleared (was %s)", family.display_name, device_id, key, previous)
