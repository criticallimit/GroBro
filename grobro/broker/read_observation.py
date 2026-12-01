"""Process-local observation of a single migration register read.

No payload values are stored. No MQTT publishes or device commands occur here.
The protocol has no request ID, so matching traffic is not causal proof.
"""
from contextlib import contextmanager
import threading

_LOCK = threading.Lock()
_active = None


class ReadObservation:
    def __init__(self, device_id, register_name, nonce):
        self.key = (device_id, register_name)
        self.nonce = nonce
        self.requested = False
        self.accepted = False
        self.response = False
        self.done = threading.Event()


@contextmanager
def observe_read(device_id, register_name, nonce):
    global _active
    observation = ReadObservation(device_id, register_name, nonce)
    with _LOCK:
        if _active is not None:
            raise RuntimeError("Register observation already running")
        _active = observation
    try:
        yield observation
    finally:
        with _LOCK:
            _active = None


def note_request(device_id, register_name, payload, retained):
    if _active is None or retained:
        return None
    with _LOCK:
        item = _active
        if item is not None and item.key == (device_id, register_name) and payload == item.nonce and not item.requested:
            item.requested = True
            return item
    return None


def note_dispatch(item, accepted):
    if item is None:
        return
    with _LOCK:
        if item is _active:
            item.accepted = accepted is True
            if item.accepted and item.response:
                item.done.set()


def note_response(device_id, register_name):
    if _active is None:
        return
    with _LOCK:
        item = _active
        if item is not None and item.requested and item.key == (device_id, register_name):
            item.response = True
            if item.accepted:
                item.done.set()
