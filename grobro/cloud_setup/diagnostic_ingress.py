"""Isolated Better GroBro cloud diagnostics Ingress.

No MQTT client, broker, HA bridge, shared filesystem, or register writes.
Account inventory is deliberately not compared to the production add-on.
"""
from http import HTTPStatus
from urllib.parse import urlsplit
from grobro.ha.battery_ingress import BatteryIngressHandler, BoundedIngressServer
from grobro.cloud_setup.discovery import classify_devices
from grobro.cloud_setup.portal import portal_session, PortalError
from grobro.cloud_setup.report import build_report
import threading

_LOCK = threading.Lock()
_HTML = """<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Better GroBro – Diagnose</title>
<style>body{font:15px system-ui;color:#e5edf5;background:#0b1724;margin:0;padding:24px}main{max-width:680px;margin:auto}section{border:1px solid #34516a;background:#132638;padding:20px;border-radius:12px}label{display:block;margin:12px 0 5px}input:not([type=checkbox]){display:block;box-sizing:border-box;width:100%;padding:10px;border:1px solid #34516a;border-radius:6px;color:inherit;background:#0b1724}button{padding:10px 16px;margin:12px 8px 0 0;color:inherit;background:#1f4565;border:1px solid #476781;border-radius:6px}button:disabled{opacity:.5}pre{white-space:pre-wrap;overflow-wrap:anywhere}p{line-height:1.55}.muted{color:#a7bacb}</style>
</head><body><main><h1>Better GroBro – Diagnose</h1><section>
<p>Nur lesende Cloud-Diagnose. Die produktive Installation, MQTT-Broker und Geräteparameter bleiben unverändert.</p>
<label for="user">Growatt-Benutzername</label><input id="user" autocomplete="off" maxlength="256">
<label for="pass">Growatt-Passwort</label><input id="pass" type="password" autocomplete="off" maxlength="1024">
<label><input id="read" type="checkbox" checked> Broker-Adresse und Port auslesen</label>
<button id="start" type="button">Geräte prüfen</button><button id="download" type="button" disabled>Diagnosebericht herunterladen</button>
<p id="status" role="status" class="muted"></p><pre id="result"></pre>
<p class="muted">Der Bericht enthält keine Zugangsdaten, Seriennummern oder Broker-Adressen. Die Zuordnung zur bestehenden Better-GroBro-Installation und lokale Registerprüfungen sind in dieser isolierten Diagnose nicht möglich.</p>
</section></main><script>
let report=null;const by=id=>document.getElementById(id);
by("start").onclick=async()=>{
 const user=by("user"),pass=by("pass"),start=by("start");
 if(!user.value||!pass.value){by("status").textContent="Zugangsdaten eingeben.";return;}
 const body=JSON.stringify({username:user.value,password:pass.value,read_endpoints:by("read").checked});
 user.value="";pass.value="";start.disabled=true;report=null;by("download").disabled=true;
 by("status").textContent="Cloud-Abfrage läuft ...";by("result").textContent="";
 try{
  const path=new URL(window.location.href);path.search="";path.hash="";
  if(!path.pathname.endsWith("/"))path.pathname+="/";
  const response=await fetch(new URL("api/diagnose",path),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"diagnose"},body,cache:"no-store"});
  const data=await response.json();report=data.report||null;by("download").disabled=!report;
  if(!response.ok)throw Error("failed");
  by("status").textContent="Cloud-Abfrage abgeschlossen. Keine Geräteänderungen.";
  by("result").textContent=data.devices.map(d=>[d.model,d.serial,d.endpoint?d.endpoint.host+":"+d.endpoint.port:"Endpunkt nicht bestätigt"].join(" · ")).join("\\n");
 }catch(_error){by("status").textContent="Cloud-Abfrage fehlgeschlagen. Keine Geräteänderungen.";}
 finally{start.disabled=false;}
};
by("download").onclick=()=>{if(!report)return;const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="Better-GroBro-Diagnose.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
</script></body></html>"""


def diagnose(username, password, *, read_endpoints=False):
    with portal_session(username, password) as portal:
        devices = classify_devices(portal.list_devices(), ())
        for device in devices:
            if read_endpoints and device.get("record_kind") != "inverter" and device.get("supported_family") and not device.get("is_gateway"):
                try:
                    device["endpoint"] = portal.read_endpoint(device["serial"])
                except PortalError:
                    device["endpoint_error"] = "read_failed"
    report = build_report(devices, {"ready": False, "reason": "external_broker"}, read_endpoints=read_endpoints)
    # This separate add-on cannot determine whether a device is already known
    # to the production installation. Do not report a migration candidate.
    for row in report["devices"]:
        row["status"] = "not_assessed"
    report["isolated_diagnostics"] = True
    return {"devices": [{"model": d["display_name"], "serial": d["serial"], "endpoint": d.get("endpoint")} for d in devices],
            "report": report, "writes_performed": False}


class DiagnosticHandler(BatteryIngressHandler):
    def do_GET(self):
        if self._reject_untrusted_client():
            return
        if "/api/" in urlsplit(self.path).path:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self._send_body(_HTML.encode(), "text/html; charset=utf-8")

    def do_POST(self):
        if self._reject_untrusted_client():
            return
        if not urlsplit(self.path).path.rstrip("/").endswith("/api/diagnose"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self.headers.get("X-GroBro-Setup") != "diagnose" or self.headers.get_content_type() != "application/json":
            self._send_json({"error": "Invalid diagnostic request"}, HTTPStatus.BAD_REQUEST)
            return
        payload = self._read_json_body()
        if payload is None:
            return
        user, password = payload.get("username"), payload.get("password")
        if not isinstance(user, str) or not isinstance(password, str) or not 1 <= len(user) <= 256 or not 1 <= len(password) <= 1024:
            self._send_json({"error": "Invalid credentials"}, HTTPStatus.BAD_REQUEST)
            return
        if not _LOCK.acquire(blocking=False):
            self._send_json({"error": "Diagnostic already running"}, HTTPStatus.CONFLICT)
            return
        try:
            self._send_json(diagnose(user, password, read_endpoints=payload.get("read_endpoints") is True))
        except (RuntimeError, ValueError, OSError, TypeError, KeyError):
            self._send_json({"error": "Cloud diagnostic failed", "report": {"schema": 1, "discovery_success": False, "writes_performed": False, "isolated_diagnostics": True}}, HTTPStatus.BAD_GATEWAY)
        finally:
            _LOCK.release()


def main():
    with BoundedIngressServer(("0.0.0.0", 8099), DiagnosticHandler, max_requests=4) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
