"""Private, read-only endpoint journal for explicit cloud migration preparation.

No cloud register writes. Credentials and raw portal responses are never saved.
"""
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from grobro.cloud_setup.discovery import classify_devices, known_local_serials
from grobro.cloud_setup.endpoint import discover_broker_endpoint
from grobro.cloud_setup.migration import plan_migration
from grobro.cloud_setup.portal import portal_session, SERIAL

_LOCK = threading.Lock()


def prepare_cloud_endpoint(username, password, serial, *, confirmed=False, directory=None):
    if confirmed is not True:
        raise ValueError("Explicit preparation confirmation required")
    if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
        raise ValueError("Invalid logger serial")
    with _LOCK:
        broker = discover_broker_endpoint()
        if broker.get("ready") is not True:
            raise ValueError("Internal device broker not ready")
        with portal_session(username, password) as portal:
            devices = classify_devices(portal.list_devices(), known_local_serials())
            matches = [d for d in devices if d["serial"] == serial and d["status"] == "candidate"]
            if len(matches) != 1:
                raise ValueError("Unique supported cloud logger required")
            device = matches[0]
            current = portal.read_endpoint(serial)
            plan = plan_migration(device, current, broker)
        if plan.get("reason") != "live_validation_required" or not plan.get("operations"):
            raise ValueError("Endpoint change not eligible for preparation")
        if discover_broker_endpoint() != broker:
            raise ValueError("Broker endpoint changed during preparation")
        root = Path(directory) if directory is not None else Path.cwd() / "cloud_migration"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Invalid migration directory")
        root.chmod(0o700)
        path = root / (serial + ".json")
        if path.exists() or path.is_symlink():
            raise ValueError("Original endpoint already saved; do not overwrite")
        record = {"schema": 1, "serial": serial, "family": device["family"],
                  "firmware": device.get("firmware", ""), "previous": plan["previous"],
                  "target": plan["target"], "created": int(time.time()),
                  "stage": "prepared", "writes_performed": False}
        fd, temporary = tempfile.mkstemp(prefix=".endpoint-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(record, file, separators=(",", ":"))
                file.flush()
                os.fsync(file.fileno())
            # Do not replace an existing recovery record even across processes.
            os.link(temporary, path)
        finally:
            os.unlink(temporary)
        return {"prepared": True, "writes_performed": False,
                "write_allowed": False, "reason": "live_validation_required"}


def read_recovery_plan(serial, *, directory=None):
    """Read the immutable saved endpoint without requiring cloud access.

    This is recovery information only. No local or remote commands are sent.
    """
    import ipaddress
    from grobro.cloud_setup.endpoint import LAN_NETWORKS
    from grobro.model.device_family import get_device_family

    if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
        raise ValueError("Invalid logger serial")
    with _LOCK:
        root = Path(directory) if directory is not None else Path.cwd() / "cloud_migration"
        path = root / (serial + ".json")
        if root.is_symlink() or path.is_symlink() or not path.is_file():
            raise ValueError("Original endpoint backup unavailable")
        with path.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError("Invalid endpoint backup size")
        record = json.loads(raw)
        family = get_device_family(serial)
        if (not isinstance(record, dict) or record.get("schema") != 1
                or record.get("serial") != serial or family is None
                or family.key not in {"noah", "nexa"} or record.get("family") != family.key):
            raise ValueError("Invalid endpoint backup identity")
        previous, target = record.get("previous"), record.get("target")
        if not isinstance(previous, dict) or not isinstance(target, dict):
            raise ValueError("Invalid endpoint backup")
        host, port = previous.get("host"), previous.get("port")
        if (not isinstance(host, str) or host.lower().rstrip(".") != "mqtt.growatt.com"
                or type(port) is not int or not 1 <= port <= 65535
                or type(target.get("port")) is not int or target["port"] != port):
            raise ValueError("Unverified original endpoint")
        try:
            address = ipaddress.IPv4Address(target["host"])
        except (ValueError, KeyError, TypeError):
            raise ValueError("Invalid saved LAN endpoint") from None
        if not any(address in net for net in LAN_NETWORKS):
            raise ValueError("Invalid saved LAN endpoint")
        return {"serial": serial, "family": family.key,
                "previous": {"host": host, "port": port},
                "target": {"host": str(address), "port": port},
                "operations": [{"register": 17, "value": host}],
                "write_allowed": False, "local_recovery_verified": False}
