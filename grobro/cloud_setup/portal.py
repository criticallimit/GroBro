"""Authenticated Growatt portal discovery and explicit endpoint migration for owned devices.

Protocol reference: https://github.com/PLCHome/growatt/blob/main/lib/growatt.js
No automatic writes, persisted credentials, or TLS verification bypass.
Endpoint writes are restricted to register 17 and a private LAN address.
"""
from contextlib import contextmanager
import hashlib
import http.cookiejar
import json
import re
import ssl
import time
import urllib.parse
import urllib.request

ORIGIN = "https://server.growatt.com"
MAX_RESPONSE = 2 * 1024 * 1024
MAX_PAGES = 20
MAX_PLANTS = 50
SESSION_TIMEOUT = 60
SERIAL = re.compile(r"[A-Za-z0-9]{6,40}")


class PortalError(RuntimeError):
    """Sanitized portal failure."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PortalError("Unexpected Growatt portal redirect")


class GrowattPortal:
    def __init__(self):
        self._cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            urllib.request.HTTPCookieProcessor(self._cookies),
            _NoRedirect(),
        )
        self._authenticated = False
        self._owned = set()
        self._deadline = time.monotonic() + SESSION_TIMEOUT

    def _request(self, path, fields=None):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise PortalError("Growatt discovery time limit exceeded")
        data = None if fields is None else urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(
            ORIGIN + path, data=data,
            headers={"Accept": "application/json", "User-Agent": "Better GroBro",
                     "Referer": ORIGIN + "/index",
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self._opener.open(request, timeout=min(15, remaining)) as response:
                chunks = []
                size = 0
                while size <= MAX_RESPONSE:
                    if time.monotonic() >= self._deadline:
                        raise PortalError("Growatt discovery time limit exceeded")
                    chunk = response.read1(min(65536, MAX_RESPONSE + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                raw = b"".join(chunks)
            if len(raw) > MAX_RESPONSE:
                raise PortalError("Growatt response too large")
            return json.loads(raw)
        except (OSError, ValueError, UnicodeError):
            raise PortalError("Growatt portal request failed") from None

    def login(self, username, password):
        self._deadline = time.monotonic() + SESSION_TIMEOUT
        self._cookies.clear()
        self._authenticated = False
        self._owned.clear()
        if not username or not password:
            raise PortalError("Growatt credentials required")
        result = self._request("/login", {
            "account": username, "password": "", "validateCode": "",
            "isReadPact": 0, "passwordCrc": hashlib.md5(password.encode("utf-8"), usedforsecurity=False).hexdigest(),
        })
        if not isinstance(result, dict) or result.get("result") != 1:
            self._cookies.clear()
            raise PortalError("Growatt login rejected")
        self._authenticated = True

    def _require_login(self):
        if not self._authenticated:
            raise PortalError("Growatt login required")

    def list_devices(self):
        self._require_login()
        self._owned.clear()
        plants = self._request("/index/getPlantListTitle", {})
        if not isinstance(plants, list) or len(plants) > MAX_PLANTS:
            raise PortalError("Unexpected Growatt plant list")
        devices = {}
        inverter_rows = []
        for plant in plants:
            if not isinstance(plant, dict) or "id" not in plant:
                raise PortalError("Unexpected Growatt plant")
            plant_loggers = set()
            for page in range(1, MAX_PAGES + 1):
                result = self._request("/device/getDatalogList", {
                    "datalogSn": "", "plantId": plant["id"], "currPage": page,
                })
                if not isinstance(result, dict) or not isinstance(result.get("datas"), list):
                    raise PortalError("Unexpected Growatt device list")
                for row in result["datas"]:
                    if not isinstance(row, dict):
                        continue
                    serial = row.get("sn")
                    if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
                        continue
                    plant_loggers.add(serial)
                    devices[serial] = {"serial": serial,
                                       "device_type": str(row.get("deviceTypeIndicate", "")),
                                       "firmware": str(row.get("firmwareVersion", ""))}
                try:
                    pages = int(result.get("pages", 1))
                    current = int(result.get("currPage", page))
                except (TypeError, ValueError):
                    raise PortalError("Invalid Growatt pagination") from None
                if current != page or pages > MAX_PAGES:
                    raise PortalError("Invalid Growatt pagination")
                if current >= pages:
                    break
            try:
                inverter_rows.extend(self._list_plant_inverters(plant["id"], plant_loggers))
            except PortalError:
                # The optional secondary endpoint must not hide valid loggers.
                for serial in plant_loggers:
                    devices[serial]["inverter_lookup_failed"] = True
        self._owned = set(devices)
        for row in inverter_rows:
            logger = row["logger_serial"]
            if logger and logger in devices:
                devices[logger].setdefault("inverters", []).append(row)
            elif row["serial"] not in devices:
                devices[row["serial"]] = {
                    "serial": row["serial"], "device_type": row["device_type"],
                    "firmware": "", "record_kind": "inverter",
                    "logger_serial": None,
                }
        return list(devices.values())

    def _list_plant_inverters(self, plant_id, plant_loggers):
        """Read the plant inventory, only link explicitly identified loggers."""
        rows = {}
        for page in range(1, MAX_PAGES + 1):
            result = self._request("/panel/getDevicesByPlantList", {
                "plantId": plant_id, "currPage": page,
            })
            if not isinstance(result, dict) or result.get("result") != 1:
                raise PortalError("Unexpected Growatt inverter list")
            obj = result.get("obj")
            if not isinstance(obj, dict) or not isinstance(obj.get("datas"), list):
                raise PortalError("Unexpected Growatt inverter list")
            for row in obj["datas"]:
                if not isinstance(row, dict):
                    continue
                serial = row.get("sn")
                if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
                    continue
                if row.get("plantId") is not None and str(row["plantId"]) != str(plant_id):
                    continue
                # Only accept a single unambiguous exact match to a logger in
                # this plant. Do not infer a link merely from plant membership.
                explicit = {row[key] for key in ("datalogSn", "dataLogSn", "dataloggerSn")
                            if isinstance(row.get(key), str) and row[key]}
                logger = next(iter(explicit)) if len(explicit) == 1 else None
                if logger not in plant_loggers:
                    logger = serial if not explicit and serial in plant_loggers else None
                item = {"serial": serial, "logger_serial": logger,
                        "device_type": str(row.get("deviceTypeName", ""))}
                if serial in rows and rows[serial] != item:
                    item["logger_serial"] = None
                rows[serial] = item
            try:
                pages = int(obj.get("pages", 1))
            except (TypeError, ValueError):
                raise PortalError("Invalid inverter pagination") from None
            if not 0 <= pages <= MAX_PAGES:
                raise PortalError("Invalid inverter pagination")
            if page >= pages:
                break
        return list(rows.values())

    def read_endpoint(self, serial):
        self._require_login()
        if serial not in self._owned:
            raise PortalError("Device not present in the authenticated account")
        values = []
        for register in (17, 18):
            result = self._request("/ftp.do", {
                "action": "readDatalogParam", "dataLogSn": serial,
                "paramType": "set_any_reg", "addr": register,
            })
            if not isinstance(result, dict) or str(result.get("success", "")).lower() != "ok":
                raise PortalError("Growatt did not confirm the register read")
            values.append(result.get("msg"))
        try:
            host, port = values[0], int(values[1])
            if not isinstance(host, str) or not host.strip() or len(host) > 253 or not 1 <= port <= 65535:
                raise ValueError()
        except (TypeError, ValueError):
            raise PortalError("Invalid MQTT endpoint returned by Growatt") from None
        return {"host": host.strip(), "port": port}

    def write_lan_endpoint_once(self, serial, host, *, confirmed=False):
        """One explicit R17 request; an acknowledgement is not device verification.

        Protocol: PLCHome/growatt setDataLoggerRegister, REGISTER=0.
        Never retry automatically, never change the port or restart the logger.
        """
        import ipaddress
        from grobro.cloud_setup.endpoint import LAN_NETWORKS

        self._require_login()
        if confirmed is not True or serial not in self._owned:
            raise PortalError("Owned logger and explicit confirmation required")
        try:
            address = ipaddress.IPv4Address(host)
        except (ValueError, TypeError):
            raise PortalError("Invalid LAN endpoint") from None
        if not any(address in net for net in LAN_NETWORKS):
            raise PortalError("Invalid LAN endpoint")
        result = self._request("/ftp.do", {
            "action": "setDatalogParam", "dataLogSn": serial,
            "paramType": 0, "param_1": 17, "param_2": str(address),
        })
        return isinstance(result, dict) and str(result.get("success", "")).lower() == "ok"

    def close(self):
        try:
            if self._authenticated:
                self._request("/logout")
        except PortalError:
            pass
        finally:
            self._cookies.clear()
            self._owned.clear()
            self._authenticated = False


@contextmanager
def portal_session(username, password):
    portal = GrowattPortal()
    try:
        portal.login(username, password)
        yield portal
    finally:
        portal.close()
