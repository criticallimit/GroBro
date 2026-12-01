"""Read-only live MQTT connection status for the trusted Ingress API."""
import os
from grobro.broker.transport import BuiltinTransport

_clients = None


def bind_clients(source, target):
    global _clients
    _clients = (source, target)


def snapshot():
    source_mode = os.getenv("DEVICE_BROKER", "external").strip().lower()
    target_mode = os.getenv("HA_BROKER", "external").strip().lower()
    result = {
        "source_mode": source_mode,
        "target_mode": target_mode,
        "source_connected": False,
        "target_connected": False,
        "connected_devices": None,
    }
    if _clients is None:
        return result
    source, target = _clients
    transport = source._client
    result["source_connected"] = bool(source.config_reads_ready())
    result["target_connected"] = bool(target._client.is_connected())
    if isinstance(transport, BuiltinTransport):
        info = transport.broker.device_info()
        result["connected_devices"] = sum(1 for device in info.values() if device.get("connected"))
    return result


def local_recovery_preflight(serial):
    """Run the read-only local check against the actual bound source client."""
    if _clients is None:
        raise ValueError("Device broker not initialized")
    from grobro.cloud_setup.local_recovery import prepare_local_recovery
    return prepare_local_recovery(_clients[0], serial, confirmed=True)


def local_recovery_execute(serial):
    if _clients is None:
        raise ValueError("Device broker not initialized")
    from grobro.cloud_setup.local_recovery import execute_local_recovery
    return execute_local_recovery(_clients[0], serial, confirmed=True)
