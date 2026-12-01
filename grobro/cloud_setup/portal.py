"""Read-only, authenticated Growatt portal discovery for owned devices.

Protocol reference: https://github.com/PLCHome/growatt/blob/main/lib/growatt.js
No automatic writes, persisted credentials, or TLS verification bypass.
"""
from contextlib import contextmanager
import hashlib
import http.cookiejar
import json
import re
import ssl
import urllib.parse
import urllib.request

ORIGIN = "https://server.growatt.com"
MAX_RESPONSE = 2 * 1024 * 1024
MAX_PAGES = 20
MAX_PLANTS = 50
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

    def _request(self, path, fields=None):
        data = None if fields is None else urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(
            ORIGIN + path, data=data,
            headers={"Accept": "application/json", "User-Agent": "Better GroBro",
                     "Referer": ORIGIN + "/index",
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self._opener.open(request, timeout=15) as response:
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise PortalError("Growatt response too large")
            return json.loads(raw)
        except (OSError, ValueError, UnicodeError):
            raise PortalError("Growatt portal request failed") from None

    def login(self, username, password):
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
        for plant in plants:
            if not isinstance(plant, dict) or "id" not in plant:
                raise PortalError("Unexpected Growatt plant")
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
        self._owned = set(devices)
        return list(devices.values())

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
