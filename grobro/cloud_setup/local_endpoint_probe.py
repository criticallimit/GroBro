"""Read-only local endpoint verification for a previously prepared cloud device.

Observe only decoded configuration replies for R17/R18 while a bounded
diagnostic is active. No write operation or credentials are recorded.
"""
from contextlib import contextmanager
import threading
import time

from grobro.model.mqtt_config import publish_succeeded

_LOCK = threading.Lock()
_active = None


@contextmanager
def _observe(serial, register):
    global _active
    event = threading.Event()
    item = {"serial": serial, "register": register, "event": event, "value": None}
    with _LOCK:
        if _active is not None:
            raise RuntimeError("Endpoint observation already active")
        _active = item
    try:
        yield item
    finally:
        with _LOCK:
            _active = None


def note_config_reply(serial, register, value):
    if _active is None or register not in (17, 18):
        return
    with _LOCK:
        item = _active
        if item is not None and item["serial"] == serial and item["register"] == register and not item["event"].is_set():
            item["value"] = value
            item["event"].set()


def verify_local_endpoint(source, plan, *, timeout=10):
    """Check current R17/R18 against the saved target on a live local device.

    Fresh matching replies are observations, not proof of causal attribution:
    the device protocol does not attach a unique request identifier.
    """
    from grobro.broker.transport import BuiltinTransport

    serial = plan["serial"]
    transport = source._client
    if not isinstance(transport, BuiltinTransport) or not source.config_reads_ready():
        raise ValueError("Active local device broker required")

    def connection():
        info = transport.broker.device_info().get(serial, {})
        if info.get("connected") is not True:
            raise ValueError("Saved device is not connected locally")
        return (info.get("connected_since"), info.get("logins"))

    identity = connection()
    deadline = time.monotonic() + timeout
    values = {}
    for register in (17, 18):
        if connection() != identity:
            raise ValueError("Device connection changed")
        with _observe(serial, register) as item:
            if not publish_succeeded(source.send_config_read_message(serial, register)):
                return {"endpoint_matches_target": False, "reason": "read_rejected", "write_allowed": False}
            if not item["event"].wait(max(0, deadline - time.monotonic())):
                return {"endpoint_matches_target": False, "reason": "read_timeout", "write_allowed": False}
            values[register] = item["value"]
    if connection() != identity:
        raise ValueError("Device connection changed")
    try:
        port = int(str(values[18]).strip())
    except (TypeError, ValueError):
        return {"endpoint_matches_target": False, "reason": "invalid_port", "write_allowed": False}
    host = values[17]
    matches = isinstance(host, str) and host.strip() == plan["target"]["host"] and port == plan["target"]["port"]
    return {"endpoint_matches_target": matches, "reason": "target_observed" if matches else "endpoint_mismatch",
            "write_allowed": False, "local_recovery_verified": False, "connection_identity": identity if matches else None}
