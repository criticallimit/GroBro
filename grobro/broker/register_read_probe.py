"""Read-only holding register route observation for migration diagnostics.

An observed response is evidence of fresh readback traffic, not proof of
causal correlation: the Growatt protocol has no per-request nonce here.
Unchanged values may be suppressed by the normal HA publishing path.
"""
import uuid

from grobro import model
from grobro.ha.supervisor_config import _supervisor_request
from grobro.broker.read_observation import observe_read


def observe_register_read(config, *, base_topic, device_id, register_name, timeout=10):
    base = base_topic.rstrip("/")
    if not base or any(ch in base for ch in "+#\x00"):
        raise ValueError("Invalid MQTT prefix")
    if not isinstance(device_id, str) or not device_id.isascii() or not device_id.isalnum():
        raise ValueError("Invalid device identity")
    if not isinstance(register_name, str) or not register_name.isascii() or not register_name.replace("_", "").isalnum() or register_name == "read_all":
        raise ValueError("Invalid single register name")
    known = model.get_known_registers(device_id)
    register = known.holding_registers.get(register_name) if known else None
    if register is None or register.growatt is None or register.growatt.position.size != 2 or model.is_gateway(device_id):
        raise ValueError("Unknown holding register")
    kind = register.homeassistant.type
    if kind not in {"number", "select", "switch", "time", "sensor", "button"}:
        raise ValueError("Unsupported readback type")
    command = f"{base}/button/grobro/{device_id}/{register_name}/read"
    nonce = uuid.uuid4().hex
    # The existing single-register read handler ignores the payload for reads.
    # Its observation hook matches this nonce, exact device and register.
    with observe_read(device_id, register_name, nonce.encode("ascii")) as observation:
        _supervisor_request("POST", "/homeassistant/api/services/mqtt/publish",
                            {"topic": command, "payload": nonce, "retain": False, "qos": 1})
        observed = observation.done.wait(timeout)
        return {"readback_observed": observed, "request_received": observation.requested,
                "dispatch_accepted": observation.accepted, "commands_verified": False,
                "reason": "readback_observed" if observed else "readback_not_observed"}


# Explicit family-scoped read-only probes. Never probe gateway identifiers,
# virtual holding values or the unreliable standalone NEO register zero.
_PREFERRED = {"noah": "default_power", "nexa": "default_power",
              "neo": "output_power_limit", "min_xh2": "output_power_limit"}


def select_probe_register(device_id):
    family = model.get_device_family(device_id)
    if family is None or family.is_gateway:
        return None
    name = _PREFERRED.get(family.key)
    register = family.registers.holding_registers.get(name) if name else None
    if register is None or register.growatt is None or register.growatt.position.size != 2:
        return None
    return name


def observe_device_reads(config, *, base_topic, serials, budget=20):
    """Bound the overall read observation phase and skip unsupported families."""
    import time
    deadline = time.monotonic() + budget
    devices = sorted(set(serials))
    counts = {"expected_count": len(devices), "observed_count": 0,
              "unsupported_count": 0, "attempted_count": 0}
    for device_id in devices:
        register = select_probe_register(device_id)
        if register is None:
            counts["unsupported_count"] += 1
            continue
        remaining = deadline - time.monotonic()
        # Supervisor service calls can take up to eight seconds.
        if remaining <= 8:
            continue
        counts["attempted_count"] += 1
        result = observe_register_read(config, base_topic=base_topic,
                                       device_id=device_id, register_name=register,
                                       timeout=min(5, remaining - 8))
        if result.get("readback_observed") is True:
            counts["observed_count"] += 1
    return {**counts, "readback_observed": bool(devices) and counts["observed_count"] == len(devices),
            "commands_verified": False}
