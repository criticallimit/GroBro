#!/usr/bin/env python3
"""Read-only Growatt portal probe; Python 3.11+, no third-party packages.

Run from an extracted repository: python3 tools/cloud_setup_probe.py
No MQTT connection, device writes or saved login credentials.
"""
import getpass
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from grobro.cloud_setup.portal import GrowattPortal, PortalError  # noqa: E402

PREFIXES = {
    "0PVP": "NOAH", "0HVR": "NEXA", "QMN": "NEO", "PTQ": "NEO",
    "RAQ": "ShineWeLink", "HAQ": "SPF", "ZGQ": "MIN-XH2", "VWQ": "ShineWiFi-X",
    **{p: "MIN TL-XH" for p in ("ABJ", "SKL", "XVM", "SMN", "JGQ", "HJU", "VFJ")},
    **{p: "MIN TL-X" for p in ("QYL", "XTD", "BDK", "DCF", "WVN")},
    **{p: "MIC TL-X" for p in ("FPH", "FWJ")},
    **{p: "MOD TL3-XH" for p in ("XHL", "MFK", "PYL", "JCM", "MEK", "DFK", "FMP", "FPP", "FQP", "CZM")},
    **{p: "MOD TL3-HU" for p in ("DPS", "DMS", "DKS", "DO1", "TTS", "TSS", "EGR")},
    **{p: "MID TL3-XH" for p in ("KLN", "KMN", "KNN", "RKM", "DLP")},
    "GXF": "MID TL3-XL", "NAH": "MAX TL3",
    **{p: "WIT" for p in ("0PE", "0PC", "0PH", "0HU")},
    **{p: "SPH" for p in ("YRP", "DIE", "PYH", "NLC", "NRC")},
    "WPD": "SPA",
}


def model(serial):
    return PREFIXES.get(serial[:4].upper(), PREFIXES.get(serial[:3].upper(), "unknown"))


def probe(username, password, *, read_registers=False, portal=None):
    portal = portal if portal is not None else GrowattPortal()
    report = {"schema": 1, "login_success": False, "discovery_success": False,
              "register_reads_requested": read_registers, "writes_performed": False, "devices": []}
    try:
        portal.login(username, password)
        report["login_success"] = True
        devices = portal.list_devices()
        report["discovery_success"] = True
        for device in devices:
            serial = device["serial"]
            inverter_only = device.get("record_kind") == "inverter"
            row = {
                "model": model(serial),
                "inverter_only": inverter_only,
                "linked_inverters": [model(i["serial"]) for i in device.get("inverters", [])],
                "inverter_lookup_failed": device.get("inverter_lookup_failed") is True,
                "register_read": "not_requested",
            }
            if read_registers and not inverter_only:
                try:
                    endpoint = portal.read_endpoint(serial)
                    row["register_read"] = "success"
                    row["port"] = endpoint["port"]
                    row["host_is_growatt"] = endpoint["host"].lower().rstrip(".") == "mqtt.growatt.com"
                except PortalError:
                    row["register_read"] = "failed"
            report["devices"].append(row)
    except PortalError:
        report["error"] = "discovery_failed" if report["login_success"] else "login_failed"
    finally:
        portal.close()
    return report


def main():
    if not sys.stdin.isatty():
        print("Run interactively in a terminal; do not pipe credentials.")
        return 2
    print("Growatt Cloud – rein lesender Praxistest. Keine Geraeteeinstellungen werden geaendert.")
    username = input("Growatt Benutzername: ").strip()
    password = getpass.getpass("Growatt Passwort: ")
    read_registers = input("Register 17/18 aller eigenen Datenlogger lesen? [j/N]: ").strip().lower() == "j"
    try:
        report = probe(username, password, read_registers=read_registers)
    finally:
        del password, username
    output = Path.cwd() / ("Better-GroBro-Cloud-Probe-" + time.strftime("%Y%m%d-%H%M%S") + ".json")
    with output.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2)
    print("Anonymisierter Bericht:", output)
    return 0 if report["discovery_success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
