"""Short-lived, read-only Home Assistant registry query through Supervisor."""
import json

from grobro.ha.supervisor_config import _token, _supervisor_request, SupervisorConfigError


def read_entity_registry():
    # Lazy import keeps normal MQTT operation independent of this diagnostic.
    from websockets.sync.client import connect

    try:
        with connect("ws://supervisor/core/websocket", open_timeout=5,
                     close_timeout=2, max_size=16 * 1024 * 1024,
                     proxy=None) as socket:
            hello = json.loads(socket.recv(timeout=5))
            if hello.get("type") != "auth_required":
                raise ValueError("Unexpected authentication handshake")
            socket.send(json.dumps({"type": "auth", "access_token": _token()}))
            auth = json.loads(socket.recv(timeout=5))
            if auth.get("type") != "auth_ok":
                raise ValueError("Authentication rejected")
            socket.send(json.dumps({"id": 1, "type": "config/entity_registry/list"}))
            reply = json.loads(socket.recv(timeout=8))
            if (reply.get("id") != 1 or reply.get("type") != "result"
                    or reply.get("success") is not True
                    or not isinstance(reply.get("result"), list)):
                raise ValueError("Registry query rejected")
            return reply["result"]
    except Exception:
        # Never propagate raw replies or authentication details into diagnostics.
        raise SupervisorConfigError("Home Assistant entity registry unavailable") from None


def read_entity_states():
    states = _supervisor_request("GET", "/homeassistant/api/states")
    if not isinstance(states, list):
        raise SupervisorConfigError("Invalid Home Assistant states")
    return states
