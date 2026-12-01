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
