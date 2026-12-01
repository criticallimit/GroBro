"""Small Home Assistant Ingress UI for Better GroBro battery assignment."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import zipfile
from http import HTTPStatus
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from grobro.ha.battery_position import (
    AUTO_ASSIGNMENT,
    EMPTY_ASSIGNMENT,
    _is_plausible_serial,
    load_battery_ui_state,
    save_manual_assignments,
)
from grobro.ha.device_inventory import get_device_inventory
from grobro.grobro.cloud_status import snapshot as cloud_status_snapshot
from grobro.ha.supervisor_config import (
    SupervisorConfigError,
    get_addon_options,
    get_current_process_logs,
    reset_process_log_view,
    save_addon_options,
    schedule_restart,
)

LOG = logging.getLogger(__name__)
_CLOUD_SETUP_LOCK = threading.Lock()
INGRESS_PORT = int(os.getenv("INGRESS_PORT", "8099"))
_ALLOWED_CLIENTS = {"172.30.32.2", "127.0.0.1", "::1"}

_INDEX_HTML = r"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Better GroBro</title>
  <style>
    :root {
      color-scheme: dark;
      --bg:#07111b; --bg-soft:#0b1724; --panel:#0f1d2b; --panel-2:#122334;
      --panel-3:#172b3e; --border:#24425a; --border-soft:#19344a;
      --text:#f4f8fb; --muted:#91a8ba; --accent:#18b7ff; --accent-2:#0a8fd8;
      --danger:#ff6b76; --ok:#45d483; --warning:#e4aa3d;
      --shadow:0 18px 50px rgba(0,0,0,.28);
    }
    * { box-sizing:border-box; }
    html,body { min-height:100%; }
    body {
      margin:0; padding:12px;
      font:13px/1.4 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
      background:
        radial-gradient(circle at 88% 10%,rgba(24,183,255,.08),transparent 30%),
        linear-gradient(180deg,#06101a 0%,#07121c 100%);
      color:var(--text);
    }
    body::before {
      content:"";
      position:fixed; inset:0; pointer-events:none; opacity:.38;
      background:
        linear-gradient(120deg,transparent 0 42%,rgba(24,183,255,.025) 42% 43%,transparent 43% 100%);
    }
    main {
      width:min(1180px,100%);
      min-height:640px;
      margin:0 auto;
      padding:0;
      display:grid;
      grid-template-columns:180px minmax(0,1fr);
      grid-template-rows:52px minmax(0,1fr);
      gap:0;
      overflow:hidden;
      border:1px solid #24455e;
      border-radius:13px;
      background:#07131e;
      box-shadow:0 20px 55px rgba(0,0,0,.28);
    }
    h1 { margin:0; font-size:15px; letter-spacing:-.01em; }
    h2 { margin:0 0 16px; font-size:18px; letter-spacing:-.01em; }
    h3 { margin:18px 0 10px; font-size:15px; }
    p { margin:0; }
    .muted { color:var(--muted); }

    .header {
      grid-column:1/-1; grid-row:1;
      display:flex; justify-content:space-between; align-items:center; gap:12px;
      min-height:52px;
      padding:7px 10px 7px 12px;
      background:linear-gradient(180deg,#102234,#0c1b29);
      border:0; border-bottom:1px solid #19374d;
      border-radius:0; box-shadow:none;
    }
    .header > div:first-child { position:relative; padding-left:0; }
    .header .muted { margin-top:1px; font-size:9px; }

    .tabs {
      grid-column:1; grid-row:2;
      align-self:stretch;
      position:static;
      display:flex; flex-direction:column; gap:5px;
      margin:0; padding:9px 8px;
      background:linear-gradient(180deg,#0d1c2a,#091722);
      border:0; border-right:1px solid #19374d;
      border-radius:0; box-shadow:none;
      min-height:100%;
    }
    .tabs button {
      position:relative;
      width:100%; min-width:0; min-height:34px;
      text-align:left; padding:7px 9px 7px 34px;
      border-radius:7px; border:1px solid transparent;
      background:transparent; color:#bdd0df;
      font-weight:600; cursor:pointer;
      transition:background .15s ease,border-color .15s ease,color .15s ease,transform .15s ease;
    }
    .tabs button:hover { background:#13283a; color:#fff; transform:translateX(1px); }
    .tabs button.active {
      color:#eafdff;
      background:linear-gradient(90deg,rgba(24,183,255,.22),rgba(24,183,255,.09));
      border-color:rgba(24,183,255,.34);
      box-shadow:0 0 0 1px rgba(24,183,255,.06) inset;
    }
    .tabs button::before {
      position:absolute; left:13px; top:50%; transform:translateY(-50%);
      width:16px; text-align:center; color:#7fb4d6; font-size:12px;
    }
    .tabs button.active::before { color:#29c3ff; }
    .tabs button[data-tab="overview"]::before { content:"⌂"; }
    .tabs button[data-tab="batteries"]::before { content:"▣"; }
    .tabs button[data-tab="ha"]::before { content:"◈"; }
    .tabs button[data-tab="mqtt"]::before { content:"⌁"; }
    .tabs button[data-tab="cloud"]::before { content:"☁"; }
    .tabs button[data-tab="diagnostics"]::before { content:"⚙"; }
    .tabs button[data-tab="logs"]::before { content:"≡"; }

    .tab, #config-message { grid-column:2; grid-row:2; min-width:0; padding:10px 12px 12px; }
    .cloud-leds { display:flex; flex-wrap:wrap; gap:18px; align-items:center; margin:0 0 12px; font-size:12px; color:var(--muted); }
    .cloud-leds span { display:inline-flex; gap:6px; align-items:center; }
    .cloud-led { display:inline-block; flex:none; width:9px; height:9px; border-radius:50%; background:#536575; box-shadow:0 0 0 1px #243e50; }
    .cloud-led.ok { background:var(--ok); box-shadow:0 0 7px rgba(69,212,131,.55); }
    .cloud-led.warn { background:var(--warning); }
    .cloud-led.off { background:var(--danger); }
    .tab { display:none; align-self:start; }
    .tab.active { display:block; }

    .card {
      position:relative; overflow:hidden;
      background:linear-gradient(180deg,rgba(18,35,52,.96),rgba(13,28,42,.96));
      border:1px solid var(--border-soft);
      border-radius:14px; padding:20px; margin-top:14px;
      box-shadow:0 12px 34px rgba(0,0,0,.18);
    }
    .card::after {
      content:""; position:absolute; inset:0 0 auto 0; height:1px;
      background:linear-gradient(90deg,transparent,rgba(91,205,255,.28),transparent);
      pointer-events:none;
    }

    .summary {
      display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px;
      margin-bottom:2px;
    }
    .metric {
      min-height:96px;
      background:linear-gradient(180deg,#11263a,#0d2031);
      border:1px solid var(--border-soft);
      border-radius:12px; padding:15px 16px;
      box-shadow:0 10px 25px rgba(0,0,0,.14);
    }
    .metric > span:first-child { text-transform:uppercase; letter-spacing:.07em; font-size:10px; font-weight:700; }
    .metric strong { display:block; font-size:21px; margin-top:8px; letter-spacing:-.02em; }
    #summary-state { color:var(--ok); }
    #summary-devices { margin-top:9px; }

    .header-title-row { display:flex; align-items:center; gap:8px; }
    .header-right { display:flex; align-items:center; gap:8px; }
    .compact-back { width:32px; min-width:32px; min-height:30px; padding:4px; font-size:15px; }
    .dashboard-panel[hidden] { display:none; }
    .dashboard-panel {
      margin-top:10px; padding:12px;
      border:1px solid #19384f; border-radius:12px;
      background:linear-gradient(180deg,#0e1d2b 0%,#0b1825 100%);
      box-shadow:0 12px 28px rgba(0,0,0,.16);
    }
    #tab-overview > .dashboard-panel:first-child { margin-top:0; }
    .dashboard-section-title {
      display:flex; align-items:flex-start; justify-content:space-between; gap:12px;
      margin-bottom:9px;
    }
    .dashboard-section-title h3 { margin:0 0 2px; font-size:14px; }
    .dashboard-section-title p { font-size:11px; }

    .device-cards {
      display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; align-items:stretch;
      grid-auto-rows:88px;
    }
    .device-card {
      min-width:0; display:grid;
      grid-template-columns:48px minmax(0,1fr) 72px;
      gap:12px; align-items:center;
      min-height:88px; height:88px; padding:10px 12px;
      border:1px solid #1e4058; border-radius:10px;
      background:linear-gradient(180deg,#112537,#0d1d2b);
    }
    .device-icon {
      width:44px; height:44px; display:grid; place-items:center;
      border-radius:7px; border:1px solid #bdc9d1;
      background:linear-gradient(145deg,#f7f9fa,#cbd3d8);
      color:#142832; font-weight:950; font-size:12px; line-height:1; letter-spacing:-.02em; white-space:nowrap; overflow:hidden;
      box-shadow:0 7px 14px rgba(0,0,0,.22);
    }
    .device-card strong { display:block; font-size:17px; line-height:1.05; }
    .device-serial {
      margin-top:2px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
      color:#9ab0c0; font:12px/1.35 ui-monospace,SFMono-Regular,Consolas,monospace;
    }
    .online-line { display:flex; align-items:center; gap:6px; margin-top:8px; color:#9ed3b1; font-size:12px; }
    .online-line::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--ok); }
    .online-line.status-stale { color:#e2bc79; }
    .online-line.status-stale::before { background:#e2bc79; }
    .online-line.status-offline,.online-line.status-unknown { color:#9ab0c0; }
    .online-line.status-offline::before,.online-line.status-unknown::before { background:#718393; }
    .wifi-box {
      min-width:72px; width:72px; text-align:right; color:#afc2cf; font-size:11px;
    }
    .wifi-bars {
      height:20px; display:flex; justify-content:flex-end; align-items:flex-end; gap:2px; margin-bottom:2px;
    }
    .wifi-bars span {
      display:block; width:3px; border-radius:2px 2px 0 0; background:#385366;
    }
    .wifi-bars span:nth-child(1){height:5px}.wifi-bars span:nth-child(2){height:9px}
    .wifi-bars span:nth-child(3){height:13px}.wifi-bars span:nth-child(4){height:17px}
    .wifi-bars span.on { background:#58d897; box-shadow:0 0 6px rgba(88,216,151,.20); }
    .wifi-value { white-space:nowrap; }

    .battery-cards { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; align-items:stretch; grid-auto-rows:88px; }
    .battery-card {
      display:grid; grid-template-columns:48px minmax(0,1fr) 72px;
      gap:10px; align-items:center;
      min-height:88px; height:88px; padding:10px 12px;
      border:1px solid #1d3e55; border-radius:10px;
      background:linear-gradient(180deg,#102437,#0c1c2a);
    }
    .battery-icon {
      position:relative; width:26px; height:44px; margin:auto;
      border:2px solid #6f8b9e; border-radius:4px; background:#07121b; overflow:hidden;
    }
    .battery-icon::before { content:""; position:absolute; width:10px; height:4px; left:6px; top:-6px; border-radius:2px 2px 0 0; background:#6f8b9e; }
    .battery-fill {
      position:absolute; left:3px; right:3px; bottom:3px; max-height:calc(100% - 6px);
      border-radius:2px; background:linear-gradient(180deg,#77e49e,#33bd70);
      transition:height .25s ease;
    }
    .battery-card strong { display:block; font-size:17px; line-height:1.05; }
    .battery-card .muted { font-size:12px; line-height:1.35; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .battery-assignment { margin-top:3px; color:#68cf91; font-size:12px; line-height:1.2; }
    .battery-value { min-width:72px; text-align:right; font-size:19px; line-height:1.05; font-weight:800; color:#e8f7ed; }
    .battery-value small { display:block; margin-top:4px; font-size:11px; line-height:1.2; color:#9ab0c0; font-weight:650; }

    .overview-log {
      margin:0; height:150px; min-height:150px; max-height:150px; overflow:hidden;
      white-space:pre; background:#050c12; border:1px solid #17364c; border-radius:9px;
      padding:11px 12px; color:#b8d2e2;
      font:10px/1.4 ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace;
    }
    .overview-empty {
      grid-column:1/-1; padding:18px; border:1px dashed #28485d; border-radius:9px;
      color:var(--muted); text-align:center; background:#091722;
    }

    .grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px 18px; }
    .field { min-width:0; }
    .field.full { grid-column:1/-1; }
    label { display:block; font-weight:650; margin-bottom:6px; color:#e7f0f7; }
    .help { color:var(--muted); font-size:12px; margin-top:5px; }

    input, select, button {
      min-height:42px; border-radius:9px; border:1px solid var(--border);
      background:#0a1825; color:var(--text); padding:8px 11px; font:inherit;
    }
    input,select { width:100%; outline:none; transition:border-color .15s ease,box-shadow .15s ease,background .15s ease; }
    input:focus,select:focus {
      border-color:var(--accent);
      box-shadow:0 0 0 3px rgba(24,183,255,.12);
      background:#0c1c2a;
    }
    input[type="checkbox"] {
      width:auto; min-height:auto; transform:scale(1.12); margin-right:9px;
      accent-color:var(--accent);
    }
    .check { display:flex; align-items:center; min-height:42px; color:#c6d5e0; }

    button {
      cursor:pointer;
      background:linear-gradient(180deg,#26c4ff,#08a5e7);
      color:#032034; border-color:transparent; font-weight:750;
      box-shadow:0 6px 18px rgba(0,154,222,.15);
    }
    button.secondary {
      background:#142535; color:#dce8f1; border-color:#29475f; box-shadow:none;
    }
    button:disabled { opacity:.5; cursor:default; }

    .actions { display:flex; justify-content:flex-end; gap:10px; flex-wrap:wrap; margin-top:18px; }
    .status {
      margin-top:14px; border-radius:10px; padding:11px 13px;
      border:1px solid var(--border); background:#0c1b29;
    }
    .status.ok { border-color:rgba(69,212,131,.6); }
    .status.error { border-color:rgba(255,107,118,.65); color:#ffd6da; background:#27161b; }
    .status.warning { border-color:rgba(228,170,61,.65); background:#2a2417; }

    .serials { display:flex; gap:7px; flex-wrap:wrap; margin-top:10px; }
    .chip {
      display:inline-flex; align-items:center; min-height:28px;
      border:1px solid #2a4a62; border-radius:999px;
      padding:5px 10px; color:#c9dce9; background:#0d2131;
      font-size:12px;
    }
    .chip::before {
      content:""; width:7px; height:7px; margin-right:7px; border-radius:50%;
      background:var(--ok); box-shadow:0 0 0 3px rgba(69,212,131,.11);
    }

    .battery-row {
      display:grid; grid-template-columns:minmax(180px,1fr) minmax(280px,1.4fr);
      gap:18px; align-items:center; padding:14px 0; border-top:1px solid var(--border-soft);
    }
    [hidden] { display:none !important; }
    .battery-row:first-of-type { border-top:0; }

    .section-note { margin-top:12px; color:var(--muted); font-size:12px; }
    .log-toolbar {
      display:flex; justify-content:space-between; align-items:center;
      gap:12px; flex-wrap:wrap; margin-bottom:12px;
    }
    .log-output {
      margin:0; height:420px; min-height:420px; max-height:420px;
      overflow-y:auto; overflow-x:auto; overscroll-behavior:contain;
      scrollbar-gutter:stable; touch-action:pan-y; -webkit-overflow-scrolling:touch;
      -webkit-text-size-adjust:100%; text-size-adjust:100%;
      white-space:pre; word-break:normal;
      background:#050d14; border:1px solid #1d3a50; border-radius:10px;
      padding:15px; font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace;
      color:#cce3f1;
      box-shadow:inset 0 0 0 1px rgba(255,255,255,.015);
    }

    @media (max-width:900px) {
      main { grid-template-columns:180px minmax(0,1fr); gap:14px; padding:14px; }
      .summary { grid-template-columns:1fr; }
      .metric { min-height:auto; }
      .device-cards { grid-template-columns:repeat(2,minmax(0,1fr)); }
      .battery-cards { grid-template-columns:repeat(2,minmax(0,1fr)); }
    }
    @media (max-width:700px) {
      body { padding:0; }
      main { display:block; min-height:100vh; border:0; border-radius:0; }
      .header { position:sticky; top:0; z-index:5; margin-bottom:0; border-radius:0; }
      .header #back-top { min-width:44px; }
      .tabs {
        position:sticky; top:52px; z-index:4;
        flex-direction:row; overflow-x:auto; gap:6px; padding:7px; margin-bottom:0;
        border-right:0; border-bottom:1px solid #19374d;
        scrollbar-width:none;
      }
      .tabs::-webkit-scrollbar { display:none; }
      .tabs button { width:auto; flex:0 0 auto; padding-left:36px; }
      .grid,.battery-row,.device-cards,.battery-cards { grid-template-columns:1fr; }
      .dashboard-head,.dashboard-section-title { flex-direction:column; align-items:stretch; }
      .dashboard-state { align-self:flex-start; }
      .actions button,.header button { width:100%; }
      .header { align-items:stretch; }
      .header > div:first-child { align-self:center; }
      .card { padding:16px; border-radius:12px; }
    }
  </style>
</head>
<body>
<main>
  <div class="header">
    <div>
      <div class="header-title-row">
        <h1>Better GroBro</h1>
        <span id="dashboard-version" class="version-pill">–</span>
      </div>
      <p class="muted">Konfiguration und Batterie-Zuordnung</p>
    </div>
    <div class="header-right">
      <div class="dashboard-state">
        <span id="overview-status-dot" class="status-dot"></span>
        <span id="overview-status-text">–</span>
      </div>
      <button id="back-top" type="button" class="secondary compact-back" aria-label="Zurück zum Add-on" title="Zurück zum Add-on">↩</button>
    </div>
  </div>

  <nav class="tabs">
    <button type="button" class="secondary active" data-tab="overview">Übersicht</button>
    <button type="button" class="secondary" data-tab="batteries">Batterien</button>
    <button type="button" class="secondary" data-tab="ha">Home Assistant</button>
    <button type="button" class="secondary" data-tab="mqtt">MQTT</button>
    <button type="button" class="secondary" data-tab="cloud">Growatt Cloud</button>
    <button type="button" class="secondary" data-tab="diagnostics">Diagnose</button>
    <button type="button" class="secondary" data-tab="logs">Protokoll</button>
  </nav>

  <section id="tab-overview" class="tab active">
    <div class="dashboard-panel">
      <div class="dashboard-section-title">
        <div>
          <h3>Geräte</h3>
          <p class="muted">Live erkannte Growatt-Geräte</p>
        </div>
        <span id="summary-device-count" class="count-pill">0</span>
      </div>
      <div id="overview-device-cards" class="device-cards">
        <div class="overview-empty">Noch keine Live-Telemetrie.</div>
      </div>
      <div id="summary-devices" class="serials" hidden></div>
      <strong id="summary-version" hidden>–</strong>
      <strong id="summary-state" hidden>–</strong>
    </div>

    <div class="dashboard-panel">
      <div class="dashboard-section-title">
        <div>
          <h3>Batterien</h3>
          <p class="muted">Bat1 ist der NOAH Master, Bat2–Bat4 erscheinen je nach vorhandener Batterie.</p>
        </div>
      </div>
      <div id="overview-battery-cards" class="battery-cards">
        <div class="overview-empty">Noch keine Batterie erkannt.</div>
      </div>
    </div>

    <div class="dashboard-panel">
      <div class="dashboard-section-title">
        <div>
          <h3>Aktuelle Sitzung</h3>
          <p class="muted">Letzte Better-GroBro-Protokolleinträge</p>
        </div>
      </div>
      <pre id="overview-log-output" class="overview-log">Protokoll wird geladen…</pre>
    </div>
  </section>

  <section id="tab-batteries" class="tab">
    <div class="card">
      <h2>Batterie-Einstellungen</h2>
      <div class="grid">
        <div class="field"><label>Stabile Batteriepositionen</label><div class="check"><input id="cfg-KEEP_BATTERY_POSITION" type="checkbox">NOAH/NEXA per Seriennummer stabil halten</div></div>
        <div class="field"><label for="cfg-MAX_BAT">Maximale Batterieanzahl</label><select id="cfg-MAX_BAT"><option value="auto">Automatisch</option><option>1</option><option>2</option><option>3</option><option>4</option></select></div>
      </div>
      <div class="actions config-actions"></div>
    </div>
    <div class="card">
      <h2>Batterie-Zuordnung</h2>
      <div class="grid">
        <div class="field full">
          <label for="device">Bat1 (Master)</label>
          <select id="device"></select>
        </div>
      </div>
      <div id="detected" class="serials"></div>
      <div id="row-slot2" class="battery-row"><div><label for="slot2">Bat2</label><div id="auto2" class="muted"></div></div><select id="slot2"></select></div>
      <div id="row-slot3" class="battery-row"><div><label for="slot3">Bat3</label><div id="auto3" class="muted"></div></div><select id="slot3"></select></div>
      <div id="row-slot4" class="battery-row"><div><label for="slot4">Bat4</label><div id="auto4" class="muted"></div></div><select id="slot4"></select></div>
      <div class="actions"><button id="battery-save" type="button">Batterie-Zuordnung speichern</button></div>
      <div id="battery-message" class="status" hidden></div>
    </div>
  </section>

  <section id="tab-ha" class="tab">
    <div class="card">
      <h2>Home Assistant</h2>
      <div class="grid">
        <div class="field"><label for="cfg-MAX_SLOTS">Zeitfenster</label><select id="cfg-MAX_SLOTS"><option>1</option><option>2</option><option>3</option><option>4</option><option>5</option><option>6</option><option>7</option><option>8</option><option>9</option></select><div class="help">Anzahl der Batterie-Zeitfenster in Home Assistant.</div></div>
        <div class="field"><label for="cfg-DEVICE_TIMEOUT">Geräte-Timeout (Sekunden)</label><input id="cfg-DEVICE_TIMEOUT" type="number" min="1" step="1"><div class="help">Nach dieser Zeit ohne Telemetrie werden die Entities unavailable, bleiben aber in Home Assistant erhalten.</div></div>
        <div class="field"><label>Availability-Sensor</label><div class="check"><input id="cfg-AVAILABILITY_SENSOR" type="checkbox">Zusätzlichen Online-Sensor erzeugen</div></div>
        <div class="field"><label for="cfg-HA_BASE_TOPIC">HA Basis-Topic</label><input id="cfg-HA_BASE_TOPIC" type="text"></div>
        <div class="field"><label for="cfg-MQTT_CLIENT_SUFFIX">MQTT Client-Suffix</label><input id="cfg-MQTT_CLIENT_SUFFIX" type="text"></div>
        <div class="field"><label for="cfg-TZ">Zeitzone</label><input id="cfg-TZ" type="text" placeholder="leer = Home Assistant übernehmen"></div>
      </div>
      <div class="actions config-actions"></div>
    </div>
  </section>

  <section id="tab-mqtt" class="tab">
    <div class="card">
      <h2 id="broker-auto-title">Automatische Broker-Auswahl</h2>
      <p class="muted" id="broker-auto-help">Vorhandene MQTT-Dienste prüfen. Keine Einstellungen werden automatisch geändert.</p>
      <div class="actions"><button id="broker-auto-check" type="button" class="secondary">Broker prüfen</button><button id="broker-auto-apply" type="button" class="secondary" hidden disabled>Empfehlung übernehmen</button><button id="broker-auto-register" type="button" class="secondary" hidden disabled>Internen Broker anmelden</button></div>
      <div id="broker-auto-result" class="status" hidden role="status"></div>
      <details id="broker-advanced"><summary id="broker-advanced-label">Erweiterter HA-Broker-Wechsel</summary><div class="actions"><button id="migration-status-check" type="button" class="secondary">Migrationsstatus prüfen</button><button id="migration-prepare" type="button" class="secondary">Migration vorbereiten</button><button id="migration-verify" type="button" class="secondary">Migration überprüfen</button><button id="migration-activate" type="button" class="secondary">Internen Broker aktivieren</button><button id="migration-rollback" type="button" class="secondary">Zum externen Broker zurück</button><button id="migration-preview" type="button" class="secondary">Bereinigung prüfen</button></div>
      <div id="migration-status-result" class="status" hidden role="status"></div></details>
    </div>
    <div class="card">
      <h2>Growatt / Quell-MQTT</h2>
      <div class="actions" hidden><button id="source-activate" type="button" class="secondary" hidden>Internen Growatt-Broker aktivieren</button><button id="source-rollback" type="button" class="secondary" hidden>Externen Growatt-Broker wiederherstellen</button></div>
      <div id="source-transition-result" class="status" hidden role="status"></div>
      <div class="cloud-leds" role="status"><span><i id="source-broker-led" class="cloud-led"></i><b id="source-broker-status">–</b></span><span id="source-broker-count" hidden></span></div>
      <div class="grid">
        <div class="field"><label for="cfg-DEVICE_BROKER">Broker-Modus</label><select id="cfg-DEVICE_BROKER"><option value="external">Extern</option><option value="builtin">Intern</option></select></div>
        <p id="device-broker-help" class="field full help" hidden></p>
        <div class="field"><label for="cfg-DEVICE_BROKER_ALLOW">Erlaubte Seriennummern</label><input id="cfg-DEVICE_BROKER_ALLOW" type="text"></div>
        <div class="field"><label for="cfg-DEVICE_BROKER_CERT">TLS-Zertifikat</label><input id="cfg-DEVICE_BROKER_CERT" type="text"></div>
        <div class="field"><label for="cfg-DEVICE_BROKER_KEY">TLS-Schlüssel</label><input id="cfg-DEVICE_BROKER_KEY" type="text"></div>
        <div class="field"><label for="cfg-SOURCE_MQTT_HOST">Host</label><input id="cfg-SOURCE_MQTT_HOST" type="text"></div>
        <div class="field"><label for="cfg-SOURCE_MQTT_PORT">Port</label><input id="cfg-SOURCE_MQTT_PORT" type="number" min="1" max="65535"></div>
        <div class="field"><label for="cfg-SOURCE_MQTT_USER">Benutzername</label><input id="cfg-SOURCE_MQTT_USER" type="text"></div>
        <div class="field"><label for="cfg-SOURCE_MQTT_PASS">Passwort</label><input id="cfg-SOURCE_MQTT_PASS" type="password"></div>
        <div class="field"><label>TLS</label><div class="check"><input id="cfg-SOURCE_MQTT_TLS" type="checkbox">TLS aktivieren</div></div>
      </div>
    </div>
    <div class="card">
      <h2>Home Assistant / Ziel-MQTT</h2>
      <div class="cloud-leds" role="status"><span><i id="target-broker-led" class="cloud-led"></i><b id="target-broker-status">–</b></span></div>
      <div class="grid">
        <div class="field"><label for="cfg-HA_BROKER">Broker-Modus</label><select id="cfg-HA_BROKER"><option value="external">Extern</option><option value="builtin">Intern</option></select></div>
        <p id="ha-broker-help" class="field full help" hidden></p>
        <div class="field"><label for="cfg-HA_BROKER_USER">Interner Benutzername</label><input id="cfg-HA_BROKER_USER" type="text"></div>
        <div class="field"><label for="cfg-HA_BROKER_PASS">Internes Passwort</label><input id="cfg-HA_BROKER_PASS" type="password"></div>
        <div class="field"><label for="cfg-TARGET_MQTT_HOST">Host</label><input id="cfg-TARGET_MQTT_HOST" type="text"></div>
        <div class="field"><label for="cfg-TARGET_MQTT_PORT">Port</label><input id="cfg-TARGET_MQTT_PORT" type="number" min="1" max="65535"></div>
        <div class="field"><label for="cfg-TARGET_MQTT_USER">Benutzername</label><input id="cfg-TARGET_MQTT_USER" type="text"></div>
        <div class="field"><label for="cfg-TARGET_MQTT_PASS">Passwort</label><input id="cfg-TARGET_MQTT_PASS" type="password"></div>
        <div class="field"><label>TLS</label><div class="check"><input id="cfg-TARGET_MQTT_TLS" type="checkbox">TLS aktivieren</div></div>
      </div>
      <div class="actions config-actions"></div>
    </div>
  </section>

  <section id="tab-cloud" class="tab">
    <div class="card">
      <h2>Growatt Cloud</h2>
      <div id="cloud-leds" class="cloud-leds" role="status" aria-live="off">
        <span><i id="cloud-link-led" class="cloud-led"></i><b id="cloud-link-text">Verbindung: –</b></span>
        <span><i id="cloud-tx-led" class="cloud-led"></i>TX</span>
        <span><i id="cloud-rx-led" class="cloud-led"></i>RX</span>
      </div>
      <div class="grid">
        <div class="field"><label>Cloud-Weiterleitung</label><div class="check"><input id="cfg-GROWATT_CLOUD" type="checkbox">Nachrichten zur/von der Growatt Cloud weiterleiten</div></div>
        <div class="field"><label>Konfigurationsfilter</label><div class="check"><input id="cfg-GROWATT_CLOUD_CONFIG_FILTER" type="checkbox">Ferninitiierte Konfigurationsnachrichten blockieren</div></div>
      </div>
      <div class="actions config-actions"></div>
    </div>
    <div class="card">
      <h2 id="setup-title">Geräte automatisch suchen</h2>
      <p class="muted" id="setup-help">Nur lesende Suche im eigenen Growatt-Konto. Keine Geräteeinstellungen werden geändert.</p>
      <div class="grid">
        <div class="field"><label for="setup-user" id="setup-user-label">Benutzername</label><input id="setup-user" type="text" autocomplete="off" maxlength="256"></div>
        <div class="field"><label for="setup-pass" id="setup-pass-label">Passwort</label><input id="setup-pass" type="password" autocomplete="off" maxlength="1024"></div>
      </div>
      <div class="field"><label class="check"><input id="setup-read-endpoints" type="checkbox"><span id="setup-read-label">MQTT-Einstellungen prüfen (kann länger dauern)</span></label></div>
      <div class="actions"><button id="setup-discover" type="button">Geräte suchen</button><button id="setup-report" type="button" class="secondary" disabled>Diagnosebericht herunterladen</button></div>
      <div id="setup-message" class="status" hidden role="status"></div>
      <div id="setup-result" class="serials" aria-live="polite"></div>
      <div class="field"><label id="setup-serial-label" for="setup-serial">Seriennummer für Endpunktdiagnose</label><input id="setup-serial" type="text" maxlength="40" autocomplete="off"></div>
      <div class="actions"><button id="setup-save-endpoint" type="button" class="secondary">Ursprünglichen Endpunkt sichern</button><button id="setup-local-check" type="button" class="secondary">Lokalen Endpunkt prüfen</button></div>
      <div class="actions"><button id="setup-migrate" type="button" class="secondary">Gerät umstellen (experimentell)</button><button id="setup-recover" type="button" class="secondary">Originaladresse wiederherstellen (experimentell)</button></div>
      <div id="setup-endpoint-message" class="status" hidden role="status"></div>
    </div>
  </section>

  <section id="tab-diagnostics" class="tab">
    <div class="card">
      <h2>Diagnose</h2>
      <div class="grid">
        <div class="field"><label for="cfg-LOG_LEVEL">Log-Level</label><select id="cfg-LOG_LEVEL"><option>ERROR</option><option>INFO</option><option>DEBUG</option></select></div>
        <div class="field"><label>Roh-Nachrichten speichern</label><div class="check"><input id="cfg-DUMP_MESSAGES" type="checkbox">Raw MQTT Dump aktivieren</div></div>
        <div class="field full"><label for="cfg-DUMP_DIR">Dump-Verzeichnis</label><input id="cfg-DUMP_DIR" type="text"></div>
        <div class="field"><label>Register-Debug</label><div class="check"><input id="cfg-REGISTER_DEBUG" type="checkbox">Passiven Register-Debugger aktivieren</div></div>
        <div class="field"><label>Nur Änderungen</label><div class="check"><input id="cfg-REGISTER_DEBUG_CHANGES_ONLY" type="checkbox">Nach Erstwert nur Änderungen protokollieren</div></div>
        <div class="field"><label for="cfg-REGISTER_DEBUG_MAX_REGISTER">Maximales Register</label><input id="cfg-REGISTER_DEBUG_MAX_REGISTER" type="number" min="0" max="65535"></div>
        <div class="field"><label for="cfg-REGISTER_DEBUG_DIR">Register-Debug-Verzeichnis</label><input id="cfg-REGISTER_DEBUG_DIR" type="text"></div>
      </div>
      <div class="actions config-actions"></div>
    </div>
  </section>

  <section id="tab-logs" class="tab">
    <div class="card">
      <div class="log-toolbar">
        <div>
          <h2>Protokoll</h2>
          <div class="muted"><span>Protokoll seit:</span> <span id="log-started">–</span></div>
        </div>
        <div class="actions">
          <button id="log-refresh" type="button" class="secondary">Aktualisieren</button>
          <button id="log-download" type="button" class="secondary">Protokoll herunterladen</button>
          <button id="raw-dump-download" type="button" class="secondary">Raw MQTT Dump herunterladen</button>
          <button id="raw-dump-archive-download" type="button" class="secondary">Raw MQTT Dump (alle Dateien) als ZIP</button>
          <button id="cloud-traffic-download" type="button" class="secondary">Cloud-Kommunikation als ZIP</button>
          <button id="debug-clear" type="button" class="secondary" style="color:var(--danger)">Debug-Dateien und Protokoll löschen</button>
        </div>
      </div>
      <p class="section-note">Es werden nur Einträge des aktuell laufenden Better-GroBro-Prozesses angezeigt. Ältere Supervisor-Protokolle bleiben ausgeblendet.</p>
      <p class="section-note">Der Raw MQTT Dump enthält unveränderte Geräte-Nachrichten und kann vertrauliche Daten enthalten. Nur zur privaten Diagnose weitergeben.</p>
      <div id="cloud-download-message" class="status" role="status" hidden></div>
      <pre id="log-output" class="log-output">Protokoll wird geladen…</pre>
    </div>
  </section>

  <div id="config-message" class="status" hidden></div>
</main>

<script>
const AUTO="__auto__", EMPTY="__empty__";
let batteryState=null, configState=null, configBaseline=null, currentLang="de", brokerTimer=null, brokerRequestActive=false, logTimer=null, logFollowTail=true, logLastText=null;
const TEXTS={
  en:{
    "Konfiguration und Batterie-Zuordnung":"Configuration and battery assignment","Zurück zum Add-on":"Back to add-on",
    "Übersicht":"Overview","Batterien":"Batteries","Diagnose":"Diagnostics","Protokoll":"Log","Version":"Version","Add-on Status":"Add-on status",
    "Erkannte Geräte":"Detected devices","Empfohlene Konfiguration":"Recommended configuration",
    "Verwende bevorzugt diese Better-GroBro-Oberfläche. Sie bearbeitet direkt die offiziellen Home-Assistant-Add-on-Optionen; der native Konfiguration-Tab bleibt als Fallback verfügbar und verwendet dieselben Werte.":"Prefer this Better GroBro interface. It edits the official Home Assistant add-on options directly; the native Configuration tab remains available as a fallback and uses the same values.",
    "Änderungen an Better-GroBro-Optionen werden beim Start geladen. Verwende daher nach Änderungen vorzugsweise":"Changes to Better GroBro options are loaded at startup. After changing options, preferably use",
    "Speichern & Better GroBro neu starten":"Save & restart Better GroBro","Batterie-Einstellungen":"Battery settings","Batterie-Zuordnung":"Battery assignment","Bat1 (Master)":"Bat1 (Master)",
    "Zurück":"Back","Batterie-Zuordnung speichern":"Save battery assignment","Stabile Batteriepositionen":"Stable battery positions",
    "NOAH/NEXA per Seriennummer stabil halten":"Keep NOAH/NEXA stable by serial number","Maximale Batterieanzahl":"Maximum battery count",
    "Automatisch":"Automatic","Zeitfenster":"Time slots","Anzahl der Batterie-Zeitfenster in Home Assistant.":"Number of battery scheduling slots in Home Assistant.",
    "Geräte-Timeout (Sekunden)":"Device timeout (seconds)","Nach dieser Zeit ohne Telemetrie werden die Entities unavailable, bleiben aber in Home Assistant erhalten.":"After this time without telemetry, entities become unavailable but remain in Home Assistant.",
    "Availability-Sensor":"Availability sensor","Zusätzlichen Online-Sensor erzeugen":"Create an additional online sensor",
    
    "HA Basis-Topic":"HA base topic","MQTT Client-Suffix":"MQTT client suffix","Zeitzone":"Timezone",
    "Broker-Modus":"Broker mode","Extern":"External","Intern":"Internal","Erlaubte Seriennummern":"Allowed serial numbers","TLS-Zertifikat":"TLS certificate","TLS-Schlüssel":"TLS key","Interner Benutzername":"Internal username","Internes Passwort":"Internal password",
    "Growatt / Quell-MQTT":"Growatt / source MQTT","Host":"Host","Port":"Port","Benutzername":"Username","Passwort":"Password",
    "TLS aktivieren":"Enable TLS","Home Assistant / Ziel-MQTT":"Home Assistant / target MQTT","Cloud-Weiterleitung":"Cloud forwarding",
    "Nachrichten zur/von der Growatt Cloud weiterleiten":"Forward messages to/from Growatt Cloud","Konfigurationsfilter":"Configuration filter",
    "Ferninitiierte Konfigurationsnachrichten blockieren":"Block remotely initiated configuration messages","Log-Level":"Log level",
    "Debug-Dateien und Protokoll löschen":"Clear debug files and log","Roh-Nachrichten speichern":"Store raw messages","Raw MQTT Dump aktivieren":"Enable raw MQTT dump","Dump-Verzeichnis":"Dump directory",
    "Register-Debug":"Register debug","Passiven Register-Debugger aktivieren":"Enable passive register debugger","Nur Änderungen":"Changes only",
    "Nach Erstwert nur Änderungen protokollieren":"After first value, log changes only","Maximales Register":"Maximum register",
    "Register-Debug-Verzeichnis":"Register debug directory","Nicht belegt":"Not occupied",
    "Noch keine Batterie erkannt":"No battery detected yet","Protokoll seit:":"Since Better GroBro start:","Aktualisieren":"Refresh","Es werden nur Einträge des aktuell laufenden Better-GroBro-Prozesses angezeigt. Ältere Supervisor-Protokolle bleiben ausgeblendet.":"Only entries from the currently running Better GroBro process are shown. Older Supervisor logs remain hidden.","Protokoll wird geladen…":"Loading log…"
  },
  fr:{
    "Konfiguration und Batterie-Zuordnung":"Configuration et affectation des batteries","Zurück zum Add-on":"Retour à l'add-on",
    "Übersicht":"Vue d'ensemble","Batterien":"Batteries","Diagnose":"Diagnostic","Protokoll":"Journal","Version":"Version","Add-on Status":"État de l'add-on",
    "Erkannte Geräte":"Appareils détectés","Empfohlene Konfiguration":"Configuration recommandée",
    "Verwende bevorzugt diese Better-GroBro-Oberfläche. Sie bearbeitet direkt die offiziellen Home-Assistant-Add-on-Optionen; der native Konfiguration-Tab bleibt als Fallback verfügbar und verwendet dieselben Werte.":"Utilisez de préférence cette interface Better GroBro. Elle modifie directement les options officielles de l'add-on Home Assistant ; l'onglet Configuration natif reste disponible comme solution de secours et utilise les mêmes valeurs.",
    "Änderungen an Better-GroBro-Optionen werden beim Start geladen. Verwende daher nach Änderungen vorzugsweise":"Les modifications des options Better GroBro sont chargées au démarrage. Après une modification, utilisez de préférence",
    "Speichern & Better GroBro neu starten":"Enregistrer et redémarrer Better GroBro","Batterie-Einstellungen":"Paramètres de batterie","Batterie-Zuordnung":"Affectation des batteries","Bat1 (Master)":"Bat1 (Master)",
    "Zurück":"Retour","Batterie-Zuordnung speichern":"Enregistrer l'affectation","Stabile Batteriepositionen":"Positions de batterie stables",
    "NOAH/NEXA per Seriennummer stabil halten":"Maintenir NOAH/NEXA stables par numéro de série","Maximale Batterieanzahl":"Nombre maximal de batteries",
    "Automatisch":"Automatique","Zeitfenster":"Créneaux horaires","Anzahl der Batterie-Zeitfenster in Home Assistant.":"Nombre de créneaux de batterie dans Home Assistant.",
    "Geräte-Timeout (Sekunden)":"Délai de l'appareil (secondes)","Nach dieser Zeit ohne Telemetrie werden die Entities unavailable, bleiben aber in Home Assistant erhalten.":"Après ce délai sans télémétrie, les entités deviennent indisponibles mais restent dans Home Assistant.",
    "Availability-Sensor":"Capteur de disponibilité","Zusätzlichen Online-Sensor erzeugen":"Créer un capteur en ligne supplémentaire",
    
    "HA Basis-Topic":"Topic de base HA","MQTT Client-Suffix":"Suffixe client MQTT","Zeitzone":"Fuseau horaire",
    "Broker-Modus":"Mode du broker","Extern":"Externe","Intern":"Interne","Erlaubte Seriennummern":"Numéros de série autorisés","TLS-Zertifikat":"Certificat TLS","TLS-Schlüssel":"Clé TLS","Interner Benutzername":"Utilisateur interne","Internes Passwort":"Mot de passe interne",
    "Growatt / Quell-MQTT":"Growatt / MQTT source","Host":"Hôte","Port":"Port","Benutzername":"Nom d'utilisateur","Passwort":"Mot de passe",
    "TLS aktivieren":"Activer TLS","Home Assistant / Ziel-MQTT":"Home Assistant / MQTT cible","Cloud-Weiterleitung":"Transfert cloud",
    "Nachrichten zur/von der Growatt Cloud weiterleiten":"Transférer les messages vers/depuis Growatt Cloud","Konfigurationsfilter":"Filtre de configuration",
    "Ferninitiierte Konfigurationsnachrichten blockieren":"Bloquer les changements de configuration distants","Log-Level":"Niveau de journal",
    "Debug-Dateien und Protokoll löschen":"Effacer les fichiers de débogage et le journal","Roh-Nachrichten speichern":"Enregistrer les messages bruts","Raw MQTT Dump aktivieren":"Activer le dump MQTT brut","Dump-Verzeichnis":"Répertoire du dump",
    "Register-Debug":"Débogage registres","Passiven Register-Debugger aktivieren":"Activer le débogueur passif des registres","Nur Änderungen":"Modifications uniquement",
    "Nach Erstwert nur Änderungen protokollieren":"Après la première valeur, journaliser uniquement les changements","Maximales Register":"Registre maximal",
    "Register-Debug-Verzeichnis":"Répertoire de débogage des registres",
    "Nicht belegt":"Non occupé","Noch keine Batterie erkannt":"Aucune batterie détectée","Protokoll seit:":"Depuis le démarrage de Better GroBro :","Aktualisieren":"Actualiser","Es werden nur Einträge des aktuell laufenden Better-GroBro-Prozesses angezeigt. Ältere Supervisor-Protokolle bleiben ausgeblendet.":"Seules les entrées du processus Better GroBro actuellement en cours sont affichées. Les anciens journaux Supervisor restent masqués.","Protokoll wird geladen…":"Chargement du journal…"
  },
  es:{
    "Konfiguration und Batterie-Zuordnung":"Configuración y asignación de baterías","Zurück zum Add-on":"Volver al complemento",
    "Übersicht":"Resumen","Batterien":"Baterías","Diagnose":"Diagnóstico","Protokoll":"Registro","Version":"Versión","Add-on Status":"Estado del complemento",
    "Erkannte Geräte":"Dispositivos detectados","Empfohlene Konfiguration":"Configuración recomendada",
    "Verwende bevorzugt diese Better-GroBro-Oberfläche. Sie bearbeitet direkt die offiziellen Home-Assistant-Add-on-Optionen; der native Konfiguration-Tab bleibt als Fallback verfügbar und verwendet dieselben Werte.":"Use preferentemente esta interfaz de Better GroBro. Edita directamente las opciones oficiales del complemento de Home Assistant; la pestaña Configuración nativa permanece disponible como respaldo y utiliza los mismos valores.",
    "Änderungen an Better-GroBro-Optionen werden beim Start geladen. Verwende daher nach Änderungen vorzugsweise":"Los cambios de Better GroBro se cargan al iniciar. Después de cambiar opciones, use preferiblemente",
    "Speichern & Better GroBro neu starten":"Guardar y reiniciar Better GroBro","Batterie-Einstellungen":"Ajustes de batería","Batterie-Zuordnung":"Asignación de baterías","Bat1 (Master)":"Bat1 (Master)",
    "Zurück":"Volver","Batterie-Zuordnung speichern":"Guardar asignación","Stabile Batteriepositionen":"Posiciones estables de batería",
    "NOAH/NEXA per Seriennummer stabil halten":"Mantener NOAH/NEXA estables por número de serie","Maximale Batterieanzahl":"Número máximo de baterías",
    "Automatisch":"Automático","Zeitfenster":"Franjas horarias","Anzahl der Batterie-Zeitfenster in Home Assistant.":"Número de franjas de batería en Home Assistant.",
    "Geräte-Timeout (Sekunden)":"Tiempo de espera del dispositivo (segundos)","Nach dieser Zeit ohne Telemetrie werden die Entities unavailable, bleiben aber in Home Assistant erhalten.":"Tras este tiempo sin telemetría, las entidades pasan a no disponibles pero permanecen en Home Assistant.",
    "Availability-Sensor":"Sensor de disponibilidad","Zusätzlichen Online-Sensor erzeugen":"Crear un sensor en línea adicional",
    "HA Basis-Topic":"Topic base de HA","MQTT Client-Suffix":"Sufijo de cliente MQTT","Zeitzone":"Zona horaria",
    "Broker-Modus":"Modo del broker","Extern":"Externo","Intern":"Interno","Erlaubte Seriennummern":"Números de serie permitidos","TLS-Zertifikat":"Certificado TLS","TLS-Schlüssel":"Clave TLS","Interner Benutzername":"Usuario interno","Internes Passwort":"Contraseña interna",
    "Growatt / Quell-MQTT":"Growatt / MQTT origen","Host":"Host","Port":"Puerto","Benutzername":"Usuario","Passwort":"Contraseña",
    "TLS aktivieren":"Activar TLS","Home Assistant / Ziel-MQTT":"Home Assistant / MQTT destino","Cloud-Weiterleitung":"Reenvío a la nube",
    "Nachrichten zur/von der Growatt Cloud weiterleiten":"Reenviar mensajes hacia/desde Growatt Cloud","Konfigurationsfilter":"Filtro de configuración",
    "Ferninitiierte Konfigurationsnachrichten blockieren":"Bloquear cambios de configuración remotos","Log-Level":"Nivel de registro",
    "Debug-Dateien und Protokoll löschen":"Borrar archivos de depuración y registro","Roh-Nachrichten speichern":"Guardar mensajes sin procesar","Raw MQTT Dump aktivieren":"Activar volcado MQTT","Dump-Verzeichnis":"Directorio de volcado",
    "Register-Debug":"Depuración de registros","Passiven Register-Debugger aktivieren":"Activar depurador pasivo de registros","Nur Änderungen":"Solo cambios",
    "Nach Erstwert nur Änderungen protokollieren":"Tras el primer valor, registrar solo cambios","Maximales Register":"Registro máximo",
    "Register-Debug-Verzeichnis":"Directorio de depuración de registros","Nicht belegt":"No ocupado",
    "Noch keine Batterie erkannt":"Aún no se detectó ninguna batería"
  },
  nl:{
    "Konfiguration und Batterie-Zuordnung":"Configuratie en batterijtoewijzing","Zurück zum Add-on":"Terug naar add-on",
    "Übersicht":"Overzicht","Batterien":"Batterijen","Diagnose":"Diagnose","Protokoll":"Logboek","Version":"Versie","Add-on Status":"Add-onstatus",
    "Erkannte Geräte":"Gedetecteerde apparaten","Empfohlene Konfiguration":"Aanbevolen configuratie",
    "Verwende bevorzugt diese Better-GroBro-Oberfläche. Sie bearbeitet direkt die offiziellen Home-Assistant-Add-on-Optionen; der native Konfiguration-Tab bleibt als Fallback verfügbar und verwendet dieselben Werte.":"Gebruik bij voorkeur deze Better GroBro-interface. Deze bewerkt rechtstreeks de officiële Home Assistant add-onopties; het native tabblad Configuratie blijft als fallback beschikbaar en gebruikt dezelfde waarden.",
    "Änderungen an Better-GroBro-Optionen werden beim Start geladen. Verwende daher nach Änderungen vorzugsweise":"Wijzigingen in Better GroBro-opties worden bij het starten geladen. Gebruik daarom na wijzigingen bij voorkeur",
    "Speichern & Better GroBro neu starten":"Opslaan en Better GroBro herstarten","Batterie-Einstellungen":"Batterij-instellingen","Batterie-Zuordnung":"Batterijtoewijzing","Bat1 (Master)":"Bat1 (Master)",
    "Zurück":"Terug","Batterie-Zuordnung speichern":"Batterijtoewijzing opslaan","Stabile Batteriepositionen":"Stabiele batterijposities",
    "NOAH/NEXA per Seriennummer stabil halten":"NOAH/NEXA per serienummer op een vaste positie houden","Maximale Batterieanzahl":"Maximaal aantal batterijen",
    "Automatisch":"Automatisch","Zeitfenster":"Tijdsloten","Anzahl der Batterie-Zeitfenster in Home Assistant.":"Aantal batterij-tijdsloten in Home Assistant.",
    "Geräte-Timeout (Sekunden)":"Apparaattime-out (seconden)","Nach dieser Zeit ohne Telemetrie werden die Entities unavailable, bleiben aber in Home Assistant erhalten.":"Na deze tijd zonder telemetrie worden de entiteiten niet beschikbaar, maar blijven ze in Home Assistant behouden.",
    "Availability-Sensor":"Beschikbaarheidssensor","Zusätzlichen Online-Sensor erzeugen":"Extra online-sensor maken",
    "HA Basis-Topic":"HA-basistopic","MQTT Client-Suffix":"MQTT-clientsuffix","Zeitzone":"Tijdzone",
    "Broker-Modus":"Brokermodus","Extern":"Extern","Intern":"Intern","Erlaubte Seriennummern":"Toegestane serienummers","TLS-Zertifikat":"TLS-certificaat","TLS-Schlüssel":"TLS-sleutel","Interner Benutzername":"Interne gebruikersnaam","Internes Passwort":"Intern wachtwoord",
    "Growatt / Quell-MQTT":"Growatt / bron-MQTT","Host":"Host","Port":"Poort","Benutzername":"Gebruikersnaam","Passwort":"Wachtwoord",
    "TLS aktivieren":"TLS inschakelen","Home Assistant / Ziel-MQTT":"Home Assistant / doel-MQTT","Cloud-Weiterleitung":"Cloud-doorsturen",
    "Nachrichten zur/von der Growatt Cloud weiterleiten":"Berichten naar/van Growatt Cloud doorsturen","Konfigurationsfilter":"Configuratiefilter",
    "Ferninitiierte Konfigurationsnachrichten blockieren":"Op afstand gestarte configuratieberichten blokkeren","Log-Level":"Logniveau",
    "Debug-Dateien und Protokoll löschen":"Debugbestanden en log wissen","Roh-Nachrichten speichern":"Ruwe berichten opslaan","Raw MQTT Dump aktivieren":"Ruwe MQTT-dump inschakelen","Dump-Verzeichnis":"Dumpmap",
    "Register-Debug":"Registerdebug","Passiven Register-Debugger aktivieren":"Passieve registerdebugger inschakelen","Nur Änderungen":"Alleen wijzigingen",
    "Nach Erstwert nur Änderungen protokollieren":"Na de eerste waarde alleen wijzigingen loggen","Maximales Register":"Maximaal register",
    "Register-Debug-Verzeichnis":"Registerdebugmap","Nicht belegt":"Niet bezet",
    "Noch keine Batterie erkannt":"Nog geen batterij gedetecteerd","Protokoll seit:":"Sinds start van Better GroBro:","Aktualisieren":"Vernieuwen","Es werden nur Einträge des aktuell laufenden Better-GroBro-Prozesses angezeigt. Ältere Supervisor-Protokolle bleiben ausgeblendet.":"Alleen vermeldingen van het huidige Better GroBro-proces worden weergegeven. Oudere Supervisor-logboeken blijven verborgen.","Protokoll wird geladen…":"Logboek wordt geladen…"
  }
};
function t(text){return (TEXTS[currentLang]&&TEXTS[currentLang][text])||text;}
function l(values){return values[currentLang]||values.en;}
const STATUS_TEXTS={
  de:{startup:"Startet",started:"Gestartet",stopped:"Gestoppt",unknown:"Unbekannt",error:"Fehler"},
  en:{startup:"Starting",started:"Started",stopped:"Stopped",unknown:"Unknown",error:"Error"},
  fr:{startup:"Démarrage",started:"Démarré",stopped:"Arrêté",unknown:"Inconnu",error:"Erreur"},
  es:{startup:"Iniciando",started:"Iniciado",stopped:"Detenido",unknown:"Desconocido",error:"Error"},
  nl:{startup:"Starten",started:"Gestart",stopped:"Gestopt",unknown:"Onbekend",error:"Fout"}
};
function localizedAddonState(state){
  const key=String(state||"unknown").toLowerCase();
  return (STATUS_TEXTS[currentLang]&&STATUS_TEXTS[currentLang][key])||state||"–";
}
function applyLanguage(language){
  const base=String(language||"en").toLowerCase().split("-")[0];
  currentLang=["de","en","fr","es","nl"].includes(base)?base:"en";
  document.documentElement.lang=currentLang;
  const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  const nodes=[];while(walker.nextNode())nodes.push(walker.currentNode);
  for(const node of nodes){
    const parent=node.parentElement;if(!parent||["SCRIPT","STYLE"].includes(parent.tagName))continue;
    const raw=node.nodeValue,trimmed=raw.trim();if(!trimmed)continue;
    const translated=t(trimmed);if(translated!==trimmed)node.nodeValue=raw.replace(trimmed,translated);
  }
  const tz=document.getElementById("cfg-TZ");
  if(tz)tz.placeholder=l({de:"leer = Home Assistant übernehmen",fr:"vide = reprendre Home Assistant",es:"vacío = usar Home Assistant",nl:"leeg = Home Assistant gebruiken",en:"empty = use Home Assistant"});
}
function selectedHomeAssistantLanguage() {
  const fallback = navigator.language || "en";
  try {
    const stored = window.localStorage.getItem("selectedLanguage");
    if (!stored) return fallback;
    try {
      const parsed = JSON.parse(stored);
      if (typeof parsed === "string" && parsed.trim()) return parsed;
    } catch (_error) {
      // Older/custom frontends may have stored the raw language directly.
    }
    return stored;
  } catch (_error) {
    return fallback;
  }
}
const CONFIG_KEYS=[
"DEVICE_BROKER","DEVICE_BROKER_ALLOW","DEVICE_BROKER_CERT","DEVICE_BROKER_KEY","HA_BROKER","HA_BROKER_USER","HA_BROKER_PASS",
"SOURCE_MQTT_HOST","SOURCE_MQTT_PORT","SOURCE_MQTT_TLS","SOURCE_MQTT_USER","SOURCE_MQTT_PASS",
"TARGET_MQTT_HOST","TARGET_MQTT_PORT","TARGET_MQTT_TLS","TARGET_MQTT_USER","TARGET_MQTT_PASS",
"MQTT_CLIENT_SUFFIX","HA_BASE_TOPIC","GROWATT_CLOUD","GROWATT_CLOUD_CONFIG_FILTER","LOG_LEVEL",
"DUMP_MESSAGES","DUMP_DIR","REGISTER_DEBUG","REGISTER_DEBUG_DIR","REGISTER_DEBUG_MAX_REGISTER",
"REGISTER_DEBUG_CHANGES_ONLY","DEVICE_TIMEOUT","MAX_SLOTS","MAX_BAT",
"AVAILABILITY_SENSOR","TZ","KEEP_BATTERY_POSITION"];
const BOOL_KEYS=new Set(["SOURCE_MQTT_TLS","TARGET_MQTT_TLS","GROWATT_CLOUD","GROWATT_CLOUD_CONFIG_FILTER",
"DUMP_MESSAGES","REGISTER_DEBUG","REGISTER_DEBUG_CHANGES_ONLY",
"AVAILABILITY_SENSOR","KEEP_BATTERY_POSITION"]);
const INT_KEYS=new Set(["SOURCE_MQTT_PORT","TARGET_MQTT_PORT","REGISTER_DEBUG_MAX_REGISTER","DEVICE_TIMEOUT","MAX_SLOTS"]);

function apiUrl(suffix){const path=window.location.pathname.replace(/\/+$/,"");return path+"/"+suffix.replace(/^\/+/, "");}
function option(value,label,selected){const o=document.createElement("option");o.value=value;o.textContent=label;o.selected=selected;return o;}
function goBackToAddon(){try{if(window.history.length>1)window.history.back();}catch(e){console.warn(e);}}
function showMessage(id,text,kind="ok"){const el=document.getElementById(id);el.textContent=text;el.className="status "+kind;el.hidden=false;}

function activateTab(name){
  document.querySelectorAll(".tab").forEach(x=>x.classList.toggle("active",x.id==="tab-"+name));
  document.querySelectorAll("[data-tab]").forEach(x=>x.classList.toggle("active",x.dataset.tab===name));
  if(logTimer){clearInterval(logTimer);logTimer=null;}
  if(name==="logs"){
    loadLogs().catch(showError);
    logTimer=setInterval(()=>loadLogs().catch(()=>{}),5000);
  }
  if(name==="cloud")loadCloudStatus().catch(()=>{});
  if(brokerTimer){clearInterval(brokerTimer);brokerTimer=null;}
  if(name==="mqtt"){
    loadBrokerStatus();
    brokerTimer=setInterval(loadBrokerStatus,5000);
  }
}
document.querySelectorAll("[data-tab]").forEach(b=>b.addEventListener("click",()=>activateTab(b.dataset.tab)));
document.getElementById("back-top").addEventListener("click",goBackToAddon);

function currentDevice(){if(!batteryState)return null;const id=document.getElementById("device").value;return batteryState.devices.find(d=>d.device_id===id)||null;}
function configuredBatteryCount(device){
  const configured=configState&&configState.options?String(configState.options.MAX_BAT??"auto"):"auto";
  if(configured!=="auto"){
    const count=Number(configured);
    if(Number.isInteger(count))return Math.max(1,Math.min(4,count));
  }
  const detected=(device&&Array.isArray(device.detected))?device.detected:[];
  let highest=1;
  for(const item of detected){
    const slot=Number(item.physical_slot);
    if(Number.isInteger(slot))highest=Math.max(highest,Math.min(4,slot));
  }
  return highest;
}
function visibleAssignmentSlots(device){
  const maxBat=configuredBatteryCount(device);
  return [2,3,4].filter(slot=>slot<=maxBat);
}

function renderOverviewDevices(){
  const host=document.getElementById("overview-device-cards");
  const inventory=(batteryState&&Array.isArray(batteryState.inventory))?batteryState.inventory:[];
  host.replaceChildren();
  document.getElementById("summary-device-count").textContent=String(inventory.length);
  if(!inventory.length){
    const empty=document.createElement("div");empty.className="overview-empty";
    empty.textContent=l({de:"Noch keine Live-Telemetrie.",en:"No live telemetry yet.",fr:"Pas encore de télémétrie en direct.",es:"Aún no hay telemetría en vivo.",nl:"Nog geen live-telemetrie."});
    host.appendChild(empty);return;
  }
  for(const item of inventory){
    const card=document.createElement("div");card.className="device-card";
    const icon=document.createElement("div");icon.className="device-icon";
    icon.textContent=(item.display_name||"?").slice(0,5);
    const body=document.createElement("div");
    const name=document.createElement("strong");name.textContent=item.display_name||"UNKNOWN";
    const serial=document.createElement("div");serial.className="device-serial";serial.textContent=item.device_id||"";
    const online=document.createElement("div");online.className="online-line";
    const status=item.connection_status==="online"?"online":"offline";
    online.classList.add("status-"+status);
    online.textContent=status==="online"
      ? l({de:"Online",en:"Online",fr:"En ligne",es:"En línea",nl:"Online"})
      : l({de:"Offline",en:"Offline",fr:"Hors ligne",es:"Desconectado",nl:"Offline"});
    body.append(name,serial,online);

    const wifi=document.createElement("div");wifi.className="wifi-box";
    const bars=document.createElement("div");bars.className="wifi-bars";
    const rawSignalValue=item.wifi_signal_strength ?? item.wifi_signal ?? null;
    const rawSignal=Number(rawSignalValue);
    // A cached RSSI does not prove connectivity after telemetry stops.
    const dbm=(status==="online" && Number.isFinite(rawSignal) && rawSignal<0 && rawSignal>=-120)?rawSignal:NaN;
    let level=0;
    if(Number.isFinite(dbm)){
      level=dbm>=-55?4:dbm>=-65?3:dbm>=-75?2:1;
    }
    for(let i=1;i<=4;i++){
      const bar=document.createElement("span");if(i<=level)bar.className="on";bars.appendChild(bar);
    }
    const wifiValue=document.createElement("div");wifiValue.className="wifi-value";
    wifiValue.textContent=Number.isFinite(dbm)?Math.round(dbm)+" dBm":"–";
    wifi.append(bars,wifiValue);

    card.append(icon,body,wifi);host.appendChild(card);
  }
}

function clampSoc(value){
  if(value===null||value===undefined||value==="")return null;
  const number=Number(value);
  if(!Number.isFinite(number))return null;
  return Math.max(0,Math.min(100,number));
}

function renderOverviewBatteries(){
  const host=document.getElementById("overview-battery-cards");host.replaceChildren();
  const inventory=(batteryState&&Array.isArray(batteryState.inventory))?batteryState.inventory:[];
  const positionDevices=(batteryState&&Array.isArray(batteryState.devices))?batteryState.devices:[];
  const noahDevices=inventory.filter(item=>String(item.family||"").toLowerCase()==="noah");
  let count=0;

  for(const item of noahDevices){
    const positionDevice=positionDevices.find(device=>device.device_id===item.device_id)||{
      device_id:item.device_id,detected:[],automatic:{},manual:{}
    };
    const liveBatteries=Array.isArray(item.batteries)?item.batteries:[];
    for(const battery of liveBatteries){
      const slot=Number(battery.slot);
      if(!Number.isInteger(slot)||slot<1||slot>4)continue;
      count++;

      const soc=clampSoc(battery.soc);
      // The backend has already applied manual/stable slot remapping to
      // both serial fragments and measurements. Do not map them a second time.
      const serial=slot===1?item.device_id:(battery.serial||"");
      const card=document.createElement("div");card.className="battery-card";

      const icon=document.createElement("div");icon.className="battery-icon";
      const fill=document.createElement("span");fill.className="battery-fill";
      fill.style.height=(soc===null?0:soc)+"%";icon.appendChild(fill);

      const body=document.createElement("div");
      const title=document.createElement("strong");
      title.textContent="Bat "+slot;

      const serialLine=document.createElement("div");serialLine.className="muted";
      serialLine.textContent=serial||item.device_id;

      const assignment=document.createElement("div");assignment.className="battery-assignment";
      if(slot===1){
        assignment.textContent=l({de:"Master-Batterie",en:"Master battery",fr:"Batterie maître",es:"Batería maestra",nl:"Masterbatterij"});
      }else{
        const manual=serial&&positionDevice.manual&&positionDevice.manual[String(slot)]===serial;
        const stable=serial&&batteryState.keep_battery_position&&positionDevice.automatic&&positionDevice.automatic[String(slot)]===serial;
        assignment.textContent=manual
          ? l({de:"Manuell zugeordnet",en:"Manually assigned",fr:"Affectation manuelle",es:"Asignación manual",nl:"Handmatig toegewezen"})
          : stable
            ? l({de:"Stabil automatisch zugeordnet",en:"Stable automatic assignment",fr:"Affectation automatique stable",es:"Asignación automática estable",nl:"Stabiele automatische toewijzing"})
            : l({de:"Live erkannt",en:"Detected live",fr:"Détectée en direct",es:"Detectada en vivo",nl:"Live gedetecteerd"});
      }

      body.append(title,serialLine,assignment);

      const value=document.createElement("div");value.className="battery-value";
      value.textContent=soc===null?"–":Math.round(soc)+"%";
      const detail=document.createElement("small");
      const cachedMinutes=battery.soc_cached_minutes ?? battery.temperature_cached_minutes;
      detail.textContent=cachedMinutes!==undefined&&cachedMinutes!==null
        ? l({de:"Letzter Wert vor",en:"Last reading",fr:"Dernière mesure",es:"Última lectura",nl:"Laatste meting"})+" "+Math.round(cachedMinutes)+" min"
        : battery.temperature===undefined||battery.temperature===null
          ? l({de:"Live SoC",en:"Live SoC",fr:"SoC en direct",es:"SoC en vivo",nl:"Live SoC"})
          : Number(battery.temperature).toFixed(1)+" °C";
      value.appendChild(detail);

      card.append(icon,body,value);host.appendChild(card);
    }

    // Show currently stored energy alongside the existing batteries with
    // exactly the same battery-card and battery-icon components.
    const energy=Number(item.battery_stored_energy_kwh);
    if(item.battery_stored_energy_kwh!==null &&
       item.battery_stored_energy_kwh!==undefined &&
       item.battery_stored_energy_kwh!=="" &&
       Number.isFinite(energy) && energy>=0){
      const soc=clampSoc(item.tot_bat_soc_pct);
      const card=document.createElement("div");card.className="battery-card";
      const icon=document.createElement("div");icon.className="battery-icon";
      const fill=document.createElement("span");fill.className="battery-fill";
      fill.style.height=(soc===null?0:soc)+"%";icon.appendChild(fill);

      const body=document.createElement("div");
      const title=document.createElement("strong");
      title.textContent=l({de:"Gesamt",en:"Total",fr:"Total",es:"Total",nl:"Totaal"});
      const serialLine=document.createElement("div");serialLine.className="muted";
      serialLine.textContent=item.device_id||"";
      const assignment=document.createElement("div");assignment.className="battery-assignment";
      assignment.textContent=l({de:"Aktuell gespeichert",en:"Currently stored",fr:"Énergie stockée",es:"Energía almacenada",nl:"Momenteel opgeslagen"});
      body.append(title,serialLine,assignment);

      const value=document.createElement("div");value.className="battery-value";
      value.textContent=energy.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
      const unit=document.createElement("small");unit.textContent="kWh";
      value.appendChild(unit);
      card.append(icon,body,value);host.appendChild(card);
      count++;
    }
  }

  if(!count){
    const empty=document.createElement("div");empty.className="overview-empty";
    empty.textContent=l({
      de:"Noch keine NOAH-Batteriedaten empfangen. Bat1 ist der NOAH Master; Bat2 bis Bat4 erscheinen automatisch, sobald sie vorhanden sind.",
      en:"No NOAH battery telemetry received yet. Bat1 is the NOAH master; Bat2 to Bat4 appear automatically when present.",
      fr:"Aucune télémétrie de batterie NOAH reçue. Bat1 est le maître NOAH ; Bat2 à Bat4 apparaissent automatiquement lorsqu'elles sont présentes.",
      es:"Aún no se recibió telemetría de batería NOAH. Bat1 es el maestro NOAH; Bat2 a Bat4 aparecen automáticamente cuando están presentes.",
      nl:"Nog geen NOAH-batterijtelemetrie ontvangen. Bat1 is de NOAH-master; Bat2 tot Bat4 verschijnen automatisch zodra ze aanwezig zijn."
    });
    host.appendChild(empty);
  }
}

async function loadOverviewLogs(){
  const output=document.getElementById("overview-log-output");
  try{
    const r=await fetch(apiUrl("api/logs"),{cache:"no-store"});const out=await r.json();
    if(!r.ok)throw new Error(out.error||"Log");
    const text=out.logs||"";
    const lines=text.split(/\r?\n/).filter(Boolean).slice(-9);
    output.textContent=lines.length?lines.join("\n"):l({de:"Noch keine Protokolleinträge seit dem Start.",en:"No log entries since startup.",fr:"Aucune entrée de journal depuis le démarrage.",es:"No hay entradas de registro desde el inicio.",nl:"Nog geen logboekvermeldingen sinds het starten."});
  }catch(error){
    output.textContent=l({de:"Protokoll konnte nicht geladen werden.",en:"Could not load log.",fr:"Impossible de charger le journal.",es:"No se pudo cargar el registro.",nl:"Logboek kon niet worden geladen."});
  }
}

function renderBatteries(){
  const d=currentDevice(), detected=document.getElementById("detected");detected.replaceChildren();
  document.getElementById("battery-save").disabled=!d;
  const visibleSlots=visibleAssignmentSlots(d);
  for(const slot of [2,3,4]){
    const row=document.getElementById("row-slot"+slot);
    row.hidden=!visibleSlots.includes(slot);
  }
  if(!d){for(const slot of [2,3,4]){const c=document.getElementById("slot"+slot);c.replaceChildren(option(AUTO,t("Automatisch"),true));c.disabled=true;}return;}
  for(const e of d.detected){const chip=document.createElement("span");chip.className="chip";chip.textContent=e.serial+" ("+l({de:"physisch",fr:"physique",es:"física",nl:"fysiek",en:"physical"})+" Bat"+e.physical_slot+")";detected.appendChild(chip);}
  for(const slot of visibleSlots){
    const c=document.getElementById("slot"+slot), selected=d.manual[String(slot)]||AUTO, serials=d.detected.map(x=>x.serial);
    c.replaceChildren(option(AUTO,t("Automatisch"),selected===AUTO),option(EMPTY,t("Nicht belegt"),selected===EMPTY));
    if(selected!==AUTO&&selected!==EMPTY&&!serials.includes(selected))c.appendChild(option(selected,selected+" ("+l({de:"nicht erkannt",fr:"non détectée",es:"no detectada",nl:"niet gedetecteerd",en:"not detected"})+")",true));
    for(const serial of serials)c.appendChild(option(serial,serial,selected===serial));
    c.disabled=false;
    const automatic=d.automatic[String(slot)];
    document.getElementById("auto"+slot).textContent=automatic?t("Automatisch")+": "+automatic:t("Automatisch")+": "+(l({de:"noch nicht zugeordnet",fr:"pas encore attribuée",es:"aún no asignada",nl:"nog niet toegewezen",en:"not assigned yet"}));
  }
}
async function loadBatteries(){
  const r=await fetch(apiUrl("api/state"),{cache:"no-store"});if(!r.ok)throw new Error("Batteriestatus konnte nicht geladen werden");
  batteryState=await r.json();
  const summary=document.getElementById("summary-devices");summary.replaceChildren();
  const inventory=batteryState.inventory||[];
  if(!inventory.length){
    const none=document.createElement("span");none.className="muted";none.textContent=l({de:"Noch keine Live-Telemetrie",fr:"Pas encore de télémétrie en direct",es:"Aún no hay telemetría en vivo",nl:"Nog geen live-telemetrie",en:"No live telemetry yet"});summary.appendChild(none);
  }else{
    const counts={};
    for(const item of inventory)counts[item.display_name]=(counts[item.display_name]||0)+1;
    for(const name of Object.keys(counts).sort()){
      const chip=document.createElement("span");chip.className="chip";chip.textContent=counts[name]>1?name+" ×"+counts[name]:name;summary.appendChild(chip);
    }
  }
  const select=document.getElementById("device"),previous=select.value;select.replaceChildren();
  if(!batteryState.devices.length){select.appendChild(option("",t("Noch keine Batterie erkannt"),true));select.disabled=true;}
  else{select.disabled=false;for(const d of batteryState.devices)select.appendChild(option(d.device_id,d.device_id,d.device_id===previous));if(!select.value)select.selectedIndex=0;}
  renderBatteries();
  renderOverviewDevices();
  renderOverviewBatteries();
}
document.getElementById("device").addEventListener("change",renderBatteries);
document.getElementById("battery-save").addEventListener("click",async()=>{
  const d=currentDevice();if(!d)return;
  const slots=visibleAssignmentSlots(d);
  const values=slots.map(s=>document.getElementById("slot"+s).value),serials=values.filter(v=>v!==AUTO&&v!==EMPTY);
  if(new Set(serials).size!==serials.length){showMessage("battery-message",l({de:"Eine Seriennummer kann nur einer Position zugeordnet werden.",fr:"Un numéro de série ne peut être attribué qu'à une seule position.",es:"Un número de serie solo puede asignarse a una posición.",nl:"Een serienummer kan slechts aan één positie worden toegewezen.",en:"A serial number can only be assigned to one position."}),"error");return;}
  const assignments={};for(const slot of [2,3,4])assignments[String(slot)]=d.manual[String(slot)]||AUTO;
  slots.forEach((slot,i)=>assignments[String(slot)]=values[i]);
  const r=await fetch(apiUrl("api/assignments"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({device_id:d.device_id,assignments})});
  const out=await r.json();if(!r.ok){showMessage("battery-message",out.error||(l({de:"Speichern fehlgeschlagen",fr:"Échec de l'enregistrement",es:"Error al guardar",nl:"Opslaan mislukt",en:"Save failed"})),"error");return;}
  showMessage("battery-message",l({de:"Batterie-Zuordnung gespeichert. Rückkehr zum Add-on…",fr:"Affectation enregistrée. Retour à l'add-on…",es:"Asignación guardada. Volviendo al complemento…",nl:"Batterijtoewijzing opgeslagen. Terug naar de add-on…",en:"Battery assignment saved. Returning to add-on…"}));setTimeout(goBackToAddon, 900);
});

const autoBrokerLabels={
 "broker-advanced-label":{de:"Erweiterter HA-Broker-Wechsel",en:"Advanced HA broker migration",fr:"Migration avancée du broker HA",es:"Migración avanzada del broker HA",nl:"Geavanceerde HA-brokermigratie"},
 "broker-auto-title":{de:"Automatische Broker-Auswahl",en:"Automatic broker selection",fr:"Sélection automatique du broker",es:"Selección automática del broker",nl:"Automatische brokerkeuze"},
 "broker-auto-help":{de:"Vorhandene MQTT-Dienste prüfen. Keine Einstellungen werden automatisch geändert.",en:"Check existing MQTT services. No settings are changed automatically.",fr:"Vérifier les services MQTT existants. Aucun réglage modifié automatiquement.",es:"Comprobar servicios MQTT existentes. No se modifican ajustes automáticamente.",nl:"Bestaande MQTT-diensten controleren. Geen automatische wijzigingen."},
 "broker-auto-apply":{de:"Empfehlung übernehmen",en:"Apply recommendation",fr:"Appliquer la recommandation",es:"Aplicar recomendación",nl:"Advies toepassen"},
 "broker-auto-register":{de:"Internen Broker anmelden",en:"Register internal broker",fr:"Enregistrer le broker interne",es:"Registrar broker interno",nl:"Interne broker registreren"},
 "broker-auto-check":{de:"Broker prüfen",en:"Check brokers",fr:"Vérifier les brokers",es:"Comprobar brokers",nl:"Brokers controleren"}
};
function translateAutoBroker(){for(const [id,labels] of Object.entries(autoBrokerLabels))document.getElementById(id).textContent=l(labels);}
document.querySelector('[data-tab="mqtt"]')?.addEventListener("click",translateAutoBroker);
async function checkBrokerSetup(){
 const button=document.getElementById("broker-auto-check");button.disabled=true;
 document.getElementById("broker-auto-apply").disabled=true;
 try{
  const response=await fetch(apiUrl("api/broker-auto"),{cache:"no-store"});
  if(!response.ok)throw new Error("broker_check_failed");
  const decision=await response.json();
  const apply=document.getElementById("broker-auto-apply"),register=document.getElementById("broker-auto-register");
  apply.hidden=decision.can_apply!==true;apply.disabled=apply.hidden;
  register.hidden=decision.can_register!==true;register.disabled=register.hidden;
  const labels={
    external:{de:"Externer Broker empfohlen – bestehende Verbindung beibehalten bzw. prüfen.",en:"External broker recommended – keep or verify existing connection.",fr:"Broker externe recommandé – conserver ou vérifier la connexion.",es:"Broker externo recomendado – conservar o verificar conexión.",nl:"Externe broker aanbevolen – bestaande verbinding behouden of controleren."},
    builtin:{de:"Interner Broker empfohlen – keine bestehende MQTT-Integration erkannt.",en:"Internal broker recommended – no existing MQTT integration detected.",fr:"Broker interne recommandé – aucune intégration MQTT existante détectée.",es:"Broker interno recomendado – no se detectó integración MQTT.",nl:"Interne broker aanbevolen – geen bestaande MQTT-integratie gevonden."},
    unchanged:{de:"Bestehende Einstellungen beibehalten – automatische Auswahl nicht sicher möglich.",en:"Keep existing settings – automatic selection not safe.",fr:"Conserver les réglages – sélection automatique non sûre.",es:"Conservar ajustes – selección automática no segura.",nl:"Instellingen behouden – automatische keuze niet veilig."}
  };
  const active=decision.reason==="existing_connection_active";
  const activeText=decision.mode==="external"?l({de:"Vorhandener externer MQTT-Broker verbunden. Keine Umstellung erforderlich.",en:"Existing external MQTT broker connected. No change required.",fr:"Broker MQTT externe connecté. Aucun changement requis.",es:"Broker MQTT externo conectado. No requiere cambios.",nl:"Bestaande externe MQTT-broker verbonden. Geen wijziging nodig."}):l({de:"Interner HA-Broker verbunden.",en:"Internal HA broker connected.",fr:"Broker HA interne connecté.",es:"Broker HA interno conectado.",nl:"Interne HA-broker verbonden."});
  showMessage("broker-auto-result",active?activeText:l(labels[decision.mode]||labels.unchanged));
 }catch(_error){showMessage("broker-auto-result",l({de:"Broker-Prüfung fehlgeschlagen.",en:"Broker check failed.",fr:"Échec de la vérification.",es:"Error de comprobación.",nl:"Brokercontrole mislukt."}),"error");}
 finally{button.disabled=false;}
}
document.getElementById("broker-auto-check").addEventListener("click",checkBrokerSetup);
document.querySelector('[data-tab="mqtt"]')?.addEventListener("click",checkBrokerSetup);
async function brokerSetupAction(action){
 const apply=action==="apply";
 const question=apply?l({de:"Empfehlung nur für eine Neuinstallation übernehmen und Better GroBro neu starten?",en:"Apply recommendation for a new installation only and restart Better GroBro?",fr:"Appliquer la recommandation uniquement pour une nouvelle installation et redémarrer Better GroBro ?",es:"¿Aplicar recomendación solo para una instalación nueva y reiniciar Better GroBro?",nl:"Advies alleen voor een nieuwe installatie toepassen en Better GroBro herstarten?"}):l({de:"Den laufenden internen MQTT-Broker bei Home Assistant anmelden?",en:"Register the running internal MQTT broker with Home Assistant?",fr:"Enregistrer le broker MQTT interne actif auprès de Home Assistant ?",es:"¿Registrar el broker MQTT interno activo en Home Assistant?",nl:"De actieve interne MQTT-broker bij Home Assistant registreren?"});
 if(!window.confirm(question))return;
 const button=document.getElementById(apply?"broker-auto-apply":"broker-auto-register");button.disabled=true;
 try{
  const response=await fetch(apiUrl("api/broker-auto/"+action),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"broker"},body:JSON.stringify({confirm:true}),cache:"no-store"});
  const result=await response.json();if(!response.ok)throw new Error("blocked");
  showMessage("broker-auto-result",apply?l({de:"Einstellungen gespeichert. Better GroBro startet neu.",en:"Settings saved. Better GroBro is restarting.",fr:"Réglages enregistrés. Better GroBro redémarre.",es:"Ajustes guardados. Better GroBro se reinicia.",nl:"Instellingen opgeslagen. Better GroBro herstart."}):result.discovery_announced?l({de:"MQTT-Integration in Home Assistant bestätigen.",en:"Confirm the MQTT integration in Home Assistant.",fr:"Confirmer l’intégration MQTT dans Home Assistant.",es:"Confirmar la integración MQTT en Home Assistant.",nl:"Bevestig de MQTT-integratie in Home Assistant."}):l({de:"Dienst registriert. Vorhandene MQTT-Integration wurde nicht geändert.",en:"Service registered. Existing MQTT integration unchanged.",fr:"Service enregistré. Intégration MQTT existante inchangée.",es:"Servicio registrado. Integración MQTT existente sin cambios.",nl:"Dienst geregistreerd. Bestaande MQTT-integratie ongewijzigd."}));
 }catch(_error){showMessage("broker-auto-result",l({de:"Vorgang nicht bestätigt. Bestehende Broker-Konfiguration prüfen.",en:"Operation not confirmed. Check existing broker configuration.",fr:"Opération non confirmée. Vérifier la configuration du broker.",es:"Operación no confirmada. Revisar configuración del broker.",nl:"Bewerking niet bevestigd. Controleer brokerconfiguratie."}),"error");}
 finally{if(!apply)button.disabled=false;}
}
document.getElementById("broker-auto-apply").addEventListener("click",()=>brokerSetupAction("apply"));
document.getElementById("broker-auto-register").addEventListener("click",()=>brokerSetupAction("register"));
document.querySelector('[data-tab="mqtt"]')?.addEventListener("click",()=>{
 document.getElementById("migration-status-check").textContent=l({de:"Migrationsstatus prüfen",en:"Check migration status",fr:"Vérifier la migration",es:"Comprobar migración",nl:"Migratiestatus controleren"});
});
document.getElementById("migration-status-check").addEventListener("click",async()=>{
 const button=document.getElementById("migration-status-check");button.disabled=true;
 try{
  const response=await fetch(apiUrl("api/broker-migration/status"),{cache:"no-store"});
  if(!response.ok)throw new Error("status");
  const data=await response.json();
  const labels={
    idle:{de:"Keine Migration vorbereitet.",en:"No migration prepared.",fr:"Aucune migration préparée.",es:"No hay migración preparada.",nl:"Geen migratie voorbereid."},
    prepared:{de:"Sicherung vorbereitet. Neue Verbindung noch nicht bestätigt.",en:"Backup prepared. New route not confirmed.",fr:"Sauvegarde préparée. Nouvelle connexion non confirmée.",es:"Copia preparada. Nueva conexión sin confirmar.",nl:"Back-up voorbereid. Nieuwe verbinding niet bevestigd."},
    route_observed:{de:"Neuer Kommunikationsweg beobachtet. Weitere Prüfungen erforderlich.",en:"New route observed. Further checks required.",fr:"Nouvelle connexion observée. Autres contrôles nécessaires.",es:"Nueva conexión observada. Faltan comprobaciones.",nl:"Nieuwe verbinding waargenomen. Verdere controles nodig."}
  };
  let message=l(labels[data.stage]||labels.idle);
  if(data.stage!=="idle"){
   message+=" "+l({de:"Gesicherte Topics",en:"Backed-up topics",fr:"Topics sauvegardés",es:"Temas respaldados",nl:"Opgeslagen topics"})+": "+Number(data.observed_count||0)+". ";
   message+=l({de:"Entitäten",en:"Entities",fr:"Entités",es:"Entidades",nl:"Entiteiten"})+": "+Number(data.entity_count||0)+". ";
   if(data.entity_check)message+=l({de:"Nicht verfügbare Entitäten",en:"Unavailable entities",fr:"Entités indisponibles",es:"Entidades no disponibles",nl:"Niet beschikbare entiteiten"})+": "+Number(data.entity_check.unavailable_count||0)+". ";
   if(data.telemetry_check)message+=l({de:"Geräte mit neuen Messwerten",en:"Devices with fresh measurements",fr:"Appareils avec nouvelles mesures",es:"Dispositivos con nuevas mediciones",nl:"Apparaten met nieuwe metingen"})+": "+Number(data.telemetry_check.observed_count)+"/"+Number(data.telemetry_check.expected_count)+". ";
   if(data.readback_check)message+=l({de:"Geräte mit Registerantwort",en:"Devices with register response",fr:"Appareils avec réponse de registre",es:"Dispositivos con respuesta de registro",nl:"Apparaten met registerantwoord"})+": "+Number(data.readback_check.observed_count)+"/"+Number(data.readback_check.expected_count)+". ";
   if(data.cleanup_preview){
    const p=data.cleanup_preview;
    message+=l({de:"Bereinigungskandidaten (nicht freigegeben)",en:"Cleanup candidates (not authorized)",fr:"Candidats au nettoyage (non autorisé)",es:"Candidatos a limpieza (no autorizada)",nl:"Opschoningskandidaten (niet toegestaan)"})+": "+Number(p.candidate_count)+". ";
    message+=l({de:"Geänderte alte Einträge",en:"Changed old entries",fr:"Anciennes entrées modifiées",es:"Entradas antiguas modificadas",nl:"Gewijzigde oude items"})+": "+Number(p.changed_count)+". ";
    message+=l({de:"Abweichende oder fehlende neue Einträge",en:"Different or missing new entries",fr:"Nouvelles entrées différentes ou absentes",es:"Entradas nuevas diferentes o ausentes",nl:"Afwijkende of ontbrekende nieuwe items"})+": "+Number(p.new_not_matching_count)+". ";
   }



   message+=l({de:"Bereinigung gesperrt.",en:"Cleanup blocked.",fr:"Nettoyage bloqué.",es:"Limpieza bloqueada.",nl:"Opschoning geblokkeerd."});
  }
  showMessage("migration-status-result",message);
 }catch(_error){showMessage("migration-status-result",l({de:"Migrationsstatus nicht verfügbar.",en:"Migration status unavailable.",fr:"État de migration indisponible.",es:"Estado de migración no disponible.",nl:"Migratiestatus niet beschikbaar."}),"error");}
 finally{button.disabled=false;}
});
const migrationActionLabels={
 "migration-preview":{de:"Bereinigung prüfen",en:"Preview cleanup",fr:"Vérifier le nettoyage",es:"Comprobar limpieza",nl:"Opschoning controleren"},
 "migration-activate":{de:"Internen Broker aktivieren",en:"Activate internal broker",fr:"Activer le broker interne",es:"Activar broker interno",nl:"Interne broker activeren"},
 "migration-rollback":{de:"Zum externen Broker zurück",en:"Return to external broker",fr:"Revenir au broker externe",es:"Volver al broker externo",nl:"Terug naar externe broker"},
 "migration-prepare":{de:"Migration vorbereiten",en:"Prepare migration",fr:"Préparer la migration",es:"Preparar migración",nl:"Migratie voorbereiden"},
 "migration-verify":{de:"Migration überprüfen",en:"Verify migration",fr:"Vérifier la migration",es:"Verificar migración",nl:"Migratie verifiëren"}
};
document.querySelector('[data-tab="mqtt"]')?.addEventListener("click",()=>{
 for(const [id,labels] of Object.entries(migrationActionLabels))document.getElementById(id).textContent=l(labels);
});
async function migrationAction(action){
 const prepare=action==="prepare";
 const switching=action==="activate"||action==="rollback";
 const question=switching?(action==="activate"?l({de:"Internen Broker aktivieren und Better GroBro neu starten? Home Assistant muss anschließend separat umgestellt werden. Andere MQTT-Geräte können betroffen sein.",en:"Activate the internal broker and restart Better GroBro? Reconfigure Home Assistant separately afterwards. Other MQTT devices may be affected.",fr:"Activer le broker interne et redémarrer Better GroBro ? Reconfigurer Home Assistant séparément. D’autres appareils MQTT peuvent être affectés.",es:"¿Activar el broker interno y reiniciar Better GroBro? Reconfigurar Home Assistant por separado. Otros dispositivos MQTT pueden verse afectados.",nl:"Interne broker activeren en Better GroBro herstarten? Configureer Home Assistant daarna apart. Andere MQTT-apparaten kunnen worden beïnvloed."}):l({de:"Home Assistant muss bereits den alten Broker erreichen. Better GroBro zurückstellen und neu starten?",en:"Home Assistant must already reach the old broker. Restore Better GroBro and restart?",fr:"Home Assistant doit déjà joindre l’ancien broker. Restaurer Better GroBro et redémarrer ?",es:"Home Assistant debe alcanzar el broker anterior. ¿Restaurar Better GroBro y reiniciar?",nl:"Home Assistant moet de oude broker al bereiken. Better GroBro terugzetten en herstarten?"})):prepare?l({de:"Gespeicherte Broker-Einstellungen verwenden und eigene Discovery-Einträge sichern? Der Broker wird nicht gewechselt.",en:"Use saved broker settings and back up owned discovery entries? The broker will not be switched.",fr:"Utiliser les réglages enregistrés et sauvegarder les entrées propres ? Le broker ne sera pas changé.",es:"¿Usar ajustes guardados y respaldar entradas propias? No se cambiará el broker.",nl:"Opgeslagen instellingen gebruiken en eigen discovery-items opslaan? De broker wordt niet gewijzigd."}):l({de:"Neuen MQTT-Kommunikationsweg und Entitäten prüfen?",en:"Verify the new MQTT route and entities?",fr:"Vérifier la nouvelle connexion MQTT et les entités ?",es:"¿Verificar nueva ruta MQTT y entidades?",nl:"Nieuwe MQTT-route en entiteiten verifiëren?"});
 if(action!=="preview"&&!window.confirm(question))return;
 const buttons=["migration-prepare","migration-verify","migration-status-check","migration-activate","migration-rollback","migration-preview"].map(id=>document.getElementById(id));
 buttons.forEach(b=>b.disabled=true);
 try{
  const response=await fetch(apiUrl("api/broker-migration/"+action),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"broker"},body:JSON.stringify({confirm:true}),cache:"no-store"});
  if(!response.ok)throw new Error("blocked");
  const result=await response.json();
  if(result.restart_required){showMessage("migration-status-result",l({de:"Broker-Modus gespeichert. Better GroBro startet neu.",en:"Broker mode saved. Better GroBro is restarting.",fr:"Mode enregistré. Better GroBro redémarre.",es:"Modo guardado. Better GroBro se reinicia.",nl:"Broker-modus opgeslagen. Better GroBro herstart."}));return;}
  buttons[2].disabled=false;
  buttons[2].click();
 }catch(_error){showMessage("migration-status-result",l({de:"Migration nicht bestätigt. Gespeicherte Einstellungen, Broker-Verbindung und Entitäten prüfen.",en:"Migration not confirmed. Check saved settings, broker connection and entities.",fr:"Migration non confirmée. Vérifier les réglages, la connexion et les entités.",es:"Migración no confirmada. Comprobar ajustes, conexión y entidades.",nl:"Migratie niet bevestigd. Controleer instellingen, verbinding en entiteiten."}),"error");}
 finally{buttons.forEach(b=>b.disabled=false);}
}
document.getElementById("migration-prepare").addEventListener("click",()=>migrationAction("prepare"));
document.getElementById("migration-verify").addEventListener("click",()=>migrationAction("verify"));
document.getElementById("migration-activate").addEventListener("click",()=>migrationAction("activate"));
document.getElementById("migration-rollback").addEventListener("click",()=>migrationAction("rollback"));
document.getElementById("migration-preview").addEventListener("click",()=>migrationAction("preview"));
const sourceTransitionLabels={
 "source-activate":{de:"Internen Growatt-Broker aktivieren",en:"Activate internal Growatt broker",fr:"Activer le broker Growatt interne",es:"Activar broker Growatt interno",nl:"Interne Growatt-broker activeren"},
 "source-rollback":{de:"Externen Growatt-Broker wiederherstellen",en:"Restore external Growatt broker",fr:"Restaurer le broker Growatt externe",es:"Restaurar broker Growatt externo",nl:"Externe Growatt-broker herstellen"}
};
document.querySelector('[data-tab="mqtt"]')?.addEventListener("click",()=>{
 for(const [id,labels] of Object.entries(sourceTransitionLabels))document.getElementById(id).textContent=l(labels);
});
async function sourceTransition(action){
 const activate=action==="activate";
 const question=activate?l({de:"Nur den Growatt-Broker umstellen und Better GroBro neu starten? Die Growatt-Geräte müssen anschließend auf die neue Adresse umgestellt werden. HA-MQTT bleibt unverändert.",en:"Switch only the Growatt broker and restart Better GroBro? Devices must then be redirected to the new address. HA MQTT stays unchanged.",fr:"Changer uniquement le broker Growatt et redémarrer ? Les appareils doivent ensuite être redirigés. MQTT HA reste inchangé.",es:"¿Cambiar solo el broker Growatt y reiniciar? Después hay que redirigir los dispositivos. MQTT HA no cambia.",nl:"Alleen de Growatt-broker wijzigen en herstarten? Apparaten moeten daarna naar het nieuwe adres. HA MQTT blijft ongewijzigd."}):l({de:"Externen Growatt-Broker wiederherstellen und neu starten? Geräte-Endpunkte müssen separat zurückgestellt werden.",en:"Restore external Growatt broker and restart? Device endpoints must be restored separately.",fr:"Restaurer le broker Growatt externe et redémarrer ? Restaurer séparément les adresses des appareils.",es:"¿Restaurar broker Growatt externo y reiniciar? Restaurar por separado las direcciones de los dispositivos.",nl:"Externe Growatt-broker herstellen en herstarten? Apparaatadressen apart herstellen."});
 if(!window.confirm(question))return;
 const buttons=["source-activate","source-rollback"].map(id=>document.getElementById(id));
 buttons.forEach(b=>b.disabled=true);
 try{
  const response=await fetch(apiUrl("api/source-transition/"+action),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"broker"},body:JSON.stringify({confirm:true}),cache:"no-store"});
  if(!response.ok)throw new Error("blocked");
  const result=await response.json();
  if(!result.restart_required)throw new Error("not_saved");
  showMessage("source-transition-result",l({de:"Quellbroker gespeichert. Better GroBro startet neu. Geräte-Endpunkte unverändert.",en:"Source broker saved. Better GroBro is restarting. Device endpoints unchanged.",fr:"Broker source enregistré. Redémarrage. Adresses des appareils inchangées.",es:"Broker de origen guardado. Reiniciando. Direcciones de dispositivos sin cambios.",nl:"Bronbroker opgeslagen. Herstart. Apparaatadressen ongewijzigd."}));
 }catch(_error){showMessage("source-transition-result",l({de:"Wechsel blockiert. Gespeicherte Einstellungen, Portfreigabe und Broker-Verbindung prüfen.",en:"Switch blocked. Check saved settings, port mapping and broker connection.",fr:"Changement bloqué. Vérifier les réglages, le port et la connexion.",es:"Cambio bloqueado. Comprobar ajustes, puerto y conexión.",nl:"Wissel geblokkeerd. Controleer instellingen, poort en verbinding."}),"error");}
 finally{buttons.forEach(b=>b.disabled=false);}
}
document.getElementById("source-activate").addEventListener("click",()=>sourceTransition("activate"));
document.getElementById("source-rollback").addEventListener("click",()=>sourceTransition("rollback"));
function updateBrokerFields(){
  const groups=[
    ["DEVICE_BROKER",["DEVICE_BROKER_ALLOW","DEVICE_BROKER_CERT","DEVICE_BROKER_KEY"],["SOURCE_MQTT_HOST","SOURCE_MQTT_PORT","SOURCE_MQTT_USER","SOURCE_MQTT_PASS","SOURCE_MQTT_TLS"],"device-broker-help",
      l({de:"Netzwerk: 7006/tcp freigeben, sofern kein anderer Dienst den Port belegt. Zertifikat und Schlüssel leer lassen für automatische Erstellung.",en:"Network: map 7006/tcp if available. Leave certificate and key empty for automatic generation.",fr:"Réseau : mapper 7006/tcp si disponible. Laisser le certificat et la clé vides pour la génération automatique.",es:"Red: asignar 7006/tcp si está disponible. Dejar certificado y clave vacíos para generarlos automáticamente.",nl:"Netwerk: wijs 7006/tcp toe indien beschikbaar. Laat certificaat en sleutel leeg voor automatische aanmaak."})],
    ["HA_BROKER",["HA_BROKER_USER","HA_BROKER_PASS"],["TARGET_MQTT_HOST","TARGET_MQTT_PORT","TARGET_MQTT_USER","TARGET_MQTT_PASS","TARGET_MQTT_TLS"],"ha-broker-help",
      l({de:"Netzwerk: 1883/tcp freigeben (nur lokales Netz) und die MQTT-Integration von Home Assistant mit diesen Zugangsdaten verbinden. Vorhandene Portbelegung prüfen.",en:"Network: map 1883/tcp (local network only) and configure the Home Assistant MQTT integration with these credentials. Check existing port usage.",fr:"Réseau : mapper 1883/tcp (réseau local uniquement) et configurer MQTT dans Home Assistant avec ces identifiants. Vérifier les ports occupés.",es:"Red: asignar 1883/tcp (solo red local) y configurar MQTT en Home Assistant con estas credenciales. Comprobar los puertos ocupados.",nl:"Netwerk: wijs 1883/tcp toe (alleen lokaal netwerk) en configureer MQTT in Home Assistant met deze gegevens. Controleer poortgebruik."})]
  ];
  for(const [mode,internal,external,helpId,help] of groups){
    const builtin=document.getElementById("cfg-"+mode).value==="builtin";
    for(const [keys,hide] of [[internal.filter(key=>key!=="DEVICE_BROKER_ALLOW"),!builtin],[external,builtin]]){
      for(const key of keys){
        const field=document.getElementById("cfg-"+key)?.closest(".field");
        if(field)field.hidden=hide;
      }
    }
    const note=document.getElementById(helpId);
    note.hidden=mode==="HA_BROKER"&&!builtin;
    note.textContent=mode==="DEVICE_BROKER"&&!builtin?l({de:"Optional: Seriennummern kommagetrennt eintragen, speichern und unter Add-on → Netzwerk einen freien Host-Port für 7006/tcp zuweisen. Erst danach den internen Growatt-Broker aktivieren.",en:"Optional: enter comma-separated serial numbers, save, and assign a free host port for 7006/tcp in the add-on Network settings. Then activate the internal Growatt broker.",fr:"Facultatif : saisir les numéros de série séparés par des virgules, enregistrer et attribuer un port hôte libre à 7006/tcp dans Réseau. Activer ensuite le broker Growatt interne.",es:"Opcional: introducir números de serie separados por comas, guardar y asignar un puerto libre a 7006/tcp en Red. Después activar el broker Growatt interno.",nl:"Optioneel: serienummers met komma’s invoeren, opslaan en een vrije hostpoort voor 7006/tcp in Netwerk instellen. Daarna de interne Growatt-broker activeren."}):help;
  }
}
for(const key of ["DEVICE_BROKER","HA_BROKER"]){
  document.getElementById("cfg-"+key).addEventListener("change",updateBrokerFields);
}
updateBrokerFields();
function fillConfig(options){
  for(const key of CONFIG_KEYS){const el=document.getElementById("cfg-"+key);if(!el)continue;const value=options[key];if(BOOL_KEYS.has(key))el.checked=Boolean(value);else el.value=value??"";}
  updateBrokerFields();
}
document.getElementById("cfg-MAX_BAT").addEventListener("change",renderBatteries);
function collectConfig(){
  const out={};for(const key of CONFIG_KEYS){const el=document.getElementById("cfg-"+key);if(!el)continue;if(BOOL_KEYS.has(key))out[key]=el.checked;else if(INT_KEYS.has(key))out[key]=Number(el.value);else out[key]=el.value;}return out;
}
function collectConfigChanges(){
  if(configBaseline===null)throw new Error("Konfiguration konnte nicht geladen werden");
  const changes={};for(const [key,value] of Object.entries(collectConfig()))if(value!==configBaseline[key])changes[key]=value;
  return changes;
}
function renderBrokerStatus(state){
  const words={
    connected:l({de:"Verbunden",en:"Connected",fr:"Connecté",es:"Conectado",nl:"Verbonden"}),
    active:l({de:"Aktiv",en:"Active",fr:"Actif",es:"Activo",nl:"Actief"}),
    disconnected:l({de:"Nicht verbunden",en:"Disconnected",fr:"Déconnecté",es:"Desconectado",nl:"Niet verbonden"}),
    unknown:l({de:"Status unbekannt",en:"Status unknown",fr:"État inconnu",es:"Estado desconocido",nl:"Status onbekend"}),
    internal:l({de:"Intern",en:"Internal",fr:"Interne",es:"Interno",nl:"Intern"}),
    external:l({de:"Extern",en:"External",fr:"Externe",es:"Externo",nl:"Extern"})
  };
  for(const side of ["source","target"]){
    const connected=state?.[side+"_connected"];
    const mode=state?.[side+"_mode"];
    const status=connected===true?(side==="source"&&mode==="builtin"?words.active:words.connected):connected===false?words.disconnected:words.unknown;
    document.getElementById(side+"-broker-led").className="cloud-led"+(connected===true?" ok":connected===false?" off":"");
    document.getElementById(side+"-broker-status").textContent=(mode==="builtin"?words.internal+" · ":mode==="external"?words.external+" · ":"")+status;
  }

  const count=document.getElementById("source-broker-count");
  count.hidden=!(state?.source_mode==="builtin"&&state.source_connected===true&&Number.isInteger(state.connected_devices));
  count.textContent=count.hidden?"":l({de:"Verbundene Geräte",en:"Connected devices",fr:"Appareils connectés",es:"Dispositivos conectados",nl:"Verbonden apparaten"})+": "+state.connected_devices;
}
async function loadBrokerStatus(){
  if(brokerRequestActive)return;
  brokerRequestActive=true;
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),4000);
  try{
    const response=await fetch(apiUrl("api/broker-status"),{cache:"no-store",signal:controller.signal});
    if(!response.ok)throw new Error("Broker status unavailable");
    renderBrokerStatus(await response.json());
  }catch(error){renderBrokerStatus(null);}
  finally{clearTimeout(timeout);brokerRequestActive=false;}
}
async function loadCloudStatus(){
  const r=await fetch(apiUrl("api/cloud-status"),{cache:"no-store"});
  if(!r.ok)throw new Error("Cloud status unavailable");
  const state=await r.json();
  const link=document.getElementById("cloud-link-led");
  const title=document.getElementById("cloud-link-text");
  const states={
    connected:l({de:"Verbunden",en:"Connected",fr:"Connecté",es:"Conectado",nl:"Verbonden"}),
    partial:l({de:"Teilweise verbunden",en:"Partially connected",fr:"Partiellement connecté",es:"Conexión parcial",nl:"Gedeeltelijk verbonden"}),
    disconnected:l({de:"Getrennt",en:"Disconnected",fr:"Déconnecté",es:"Desconectado",nl:"Verbroken"}),
    disabled:l({de:"Ausgeschaltet",en:"Disabled",fr:"Désactivé",es:"Desactivado",nl:"Uitgeschakeld"})
  };
  link.className="cloud-led"+(state.status==="connected"?" ok":state.status==="partial"?" warn":state.status==="disconnected"?" off":"");
  title.textContent=states[state.status]||"–";
  document.getElementById("cloud-tx-led").className="cloud-led"+(state.tx?" ok":"");
  document.getElementById("cloud-rx-led").className="cloud-led"+(state.rx?" ok":"");
}
async function loadConfig(){
  const r=await fetch(apiUrl("api/config"),{cache:"no-store"});const out=await r.json();if(!r.ok)throw new Error(out.error||"Konfiguration konnte nicht geladen werden");
  configState=out;
  applyLanguage(out.language || selectedHomeAssistantLanguage());
  fillConfig(out.options||{});
  configBaseline=collectConfig();
  document.getElementById("summary-version").textContent=out.version||"–";
  document.getElementById("dashboard-version").textContent=out.version||"–";
  document.getElementById("summary-state").textContent=localizedAddonState(out.state);
  const overviewState=localizedAddonState(out.state);
  document.getElementById("overview-status-text").textContent=overviewState;
  const stateDot=document.getElementById("overview-status-dot");
  stateDot.classList.toggle("ok",String(out.state||"").toLowerCase().includes("started")||String(out.state||"").toLowerCase().includes("running"));
}
function brokerFailureMessage(reason){
 const messages={
 shared_mqtt:{de:"Andere MQTT-Entitäten verwenden den externen Broker. Diese müssen vor dem HA-Broker-Wechsel migriert werden.",en:"Other MQTT entities use the external broker. Migrate them before switching the HA broker.",fr:"D’autres entités MQTT utilisent le broker externe. Migrez-les avant le changement.",es:"Otras entidades MQTT usan el broker externo. Migrarlas antes del cambio.",nl:"Andere MQTT-entiteiten gebruiken de externe broker. Migreer deze vóór de wissel."},
 port_required:{de:"Unter Add-on → Netzwerk zuerst einen freien Host-Port für 7006/tcp einstellen.",en:"First map a free host port for 7006/tcp in the add-on Network settings.",fr:"Attribuez d’abord un port hôte libre à 7006/tcp.",es:"Asigne primero un puerto libre a 7006/tcp.",nl:"Stel eerst een vrije hostpoort voor 7006/tcp in."},
 serials_required:{de:"Zuerst gültige Seriennummern kommagetrennt eintragen und speichern.",en:"Enter valid comma-separated serial numbers and save first.",fr:"Saisissez et enregistrez d’abord les numéros de série.",es:"Introduzca y guarde primero los números de serie.",nl:"Voer eerst geldige serienummers in en sla op."},
 ha_route_unverified:{de:"Der bisherige MQTT-Kommunikationsweg von Home Assistant konnte nicht bestätigt werden.",en:"The existing Home Assistant MQTT route could not be verified.",fr:"La connexion MQTT actuelle de Home Assistant n’a pas pu être confirmée.",es:"No se pudo verificar la conexión MQTT actual de Home Assistant.",nl:"De bestaande MQTT-verbinding van Home Assistant kon niet worden bevestigd."},
 discovery_missing:{de:"Keine bestätigten Better-GroBro-Discovery-Einträge auf dem bisherigen Broker gefunden.",en:"No verified Better GroBro discovery entries found on the existing broker.",fr:"Aucune entrée discovery Better GroBro confirmée.",es:"No se encontraron entradas discovery Better GroBro verificadas.",nl:"Geen bevestigde Better GroBro-discovery-items gevonden."},
 registry_incomplete:{de:"Die vorhandenen MQTT-Entitäten konnten nicht vollständig bestätigt werden.",en:"Existing MQTT entities could not all be verified.",fr:"Toutes les entités MQTT n’ont pas pu être confirmées.",es:"No se pudieron verificar todas las entidades MQTT.",nl:"Niet alle MQTT-entiteiten konden worden bevestigd."}
 };
 return l(messages[reason]||{de:"Broker-Wechsel blockiert. Aktuelle Verbindung und gespeicherte Einstellungen prüfen.",en:"Broker switch blocked. Check the current connection and saved settings.",fr:"Changement bloqué. Vérifier la connexion et les réglages.",es:"Cambio bloqueado. Compruebe conexión y ajustes.",nl:"Wissel geblokkeerd. Controleer verbinding en instellingen."});
}
async function saveConfig(){
  const changes=collectConfigChanges();
  const modes=["DEVICE_BROKER","HA_BROKER"].filter(key=>Object.prototype.hasOwnProperty.call(changes,key));
  if(modes.length){
    const show=(message,kind="error")=>showMessage("config-message",message,kind);
    if(modes.length!==1){
      show(l({de:"Bitte jeweils nur einen Broker umstellen.",en:"Switch one broker at a time.",fr:"Changer un seul broker à la fois.",es:"Cambie un solo broker a la vez.",nl:"Wijzig één broker tegelijk."}));return;
    }
    const key=modes[0],target=changes[key];
    delete changes[key];
    if(Object.keys(changes).length){
      show(l({de:"Bitte zuerst die übrigen Einstellungen speichern: Broker-Modus auf den bisherigen Wert zurücksetzen, speichern und danach wechseln.",en:"Save other settings first: restore the previous broker mode, save, then switch.",fr:"Enregistrer d’abord les autres réglages : rétablir le mode précédent, enregistrer, puis changer.",es:"Guarde primero los otros ajustes: restaure el modo anterior, guarde y cambie después.",nl:"Sla eerst andere instellingen op: herstel de vorige modus, sla op en wissel daarna."}));return;
    }
    const question=key==="DEVICE_BROKER"?l({de:"Growatt-Broker wechseln? Die Geräteadressen müssen danach passend eingerichtet werden.",en:"Switch the Growatt broker? Device addresses must then be configured accordingly.",fr:"Changer le broker Growatt ? Configurer ensuite les adresses des appareils.",es:"¿Cambiar el broker Growatt? Configure después las direcciones de los dispositivos.",nl:"Growatt-broker wijzigen? Stel daarna de apparaatadressen in."}):l({de:"HA-Broker wechseln? Home Assistant muss anschließend den neuen Broker verwenden. Andere MQTT-Geräte dürfen dadurch nicht verloren gehen.",en:"Switch the HA broker? Home Assistant must use the new broker afterwards. Other MQTT devices must not be lost.",fr:"Changer le broker HA ? Home Assistant devra utiliser le nouveau broker. Les autres appareils MQTT doivent être préservés.",es:"¿Cambiar el broker HA? Home Assistant debe usar el nuevo broker después. No deben perderse otros dispositivos MQTT.",nl:"HA-broker wijzigen? Home Assistant moet daarna de nieuwe broker gebruiken. Andere MQTT-apparaten mogen niet verloren gaan."});
    if(!window.confirm(question))return;
    const endpoint=key==="DEVICE_BROKER"?"api/source-transition/"+(target==="builtin"?"activate":"rollback"):"api/broker-migration/switch";
    const response=await fetch(apiUrl(endpoint),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"broker"},body:JSON.stringify({confirm:true,target}),cache:"no-store"});
    const result=await response.json();
    if(!response.ok){show(brokerFailureMessage(result.reason));return;}
    show(l({de:"Broker-Modus gespeichert. Better GroBro startet neu.",en:"Broker mode saved. Better GroBro is restarting.",fr:"Mode enregistré. Better GroBro redémarre.",es:"Modo guardado. Better GroBro se reinicia.",nl:"Broker-modus opgeslagen. Better GroBro herstart."}),"ok");
    if(result.restart_required)setTimeout(goBackToAddon,900);
    return;
  }
  const r=await fetch(apiUrl("api/config"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({options:changes})});
  const out=await r.json();if(!r.ok){showMessage("config-message",out.error||(l({de:"Speichern fehlgeschlagen",fr:"Échec de l'enregistrement",es:"Error al guardar",nl:"Opslaan mislukt",en:"Save failed"})),"error");return;}
  showMessage("config-message",l({de:"Konfiguration gespeichert. Better GroBro wird neu gestartet…",fr:"Configuration enregistrée. Better GroBro redémarre…",es:"Configuración guardada. Better GroBro se reinicia…",nl:"Configuratie opgeslagen. Better GroBro wordt herstart…",en:"Configuration saved. Better GroBro is restarting…"}));setTimeout(goBackToAddon, 900);
}
for(const host of document.querySelectorAll(".config-actions")){
  const restart=document.createElement("button");restart.type="button";restart.textContent=t("Speichern & Better GroBro neu starten");restart.addEventListener("click",()=>saveConfig().catch(showError));
  host.append(restart);
}
const logOutput=document.getElementById("log-output");
logOutput.addEventListener("scroll",()=>{
  logFollowTail=logOutput.scrollHeight-logOutput.scrollTop-logOutput.clientHeight<20;
});

async function downloadLogs(){
  const button=document.getElementById("log-download");
  button.disabled=true;
  try{
    const response=await fetch(apiUrl("api/logs"),{cache:"no-store"});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||"Protokoll konnte nicht geladen werden");
    if(!data.marker_found)throw new Error(l({de:"Für diesen Start sind noch keine Protokolleinträge verfügbar.",en:"No log entries are available for this session yet.",fr:"Aucune entrée de journal disponible pour cette session.",es:"Todavía no hay registros de esta sesión.",nl:"Nog geen logboekvermeldingen beschikbaar voor deze sessie."}));
    const timestamp=new Date().toISOString().replace(/[:.]/g,"-");
    const file=new Blob([data.logs||""],{type:"text/plain;charset=utf-8"});
    const href=URL.createObjectURL(file);
    const anchor=document.createElement("a");
    anchor.href=href;
    anchor.download="Better-GroBro-Protokoll-"+timestamp+".txt";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(href),1000);
  }finally{
    button.disabled=false;
  }
}
async function downloadRawDump(){
  const button=document.getElementById("raw-dump-download");
  button.disabled=true;
  try{
    const response=await fetch(apiUrl("api/raw-dump"),{cache:"no-store"});
    if(!response.ok){
      let message=l({de:"Raw MQTT Dump nicht verfügbar. Bitte unter Diagnose aktivieren und auf neue Nachrichten warten.",en:"Raw MQTT dump unavailable. Enable it in Diagnostics and wait for messages."});
      try{const data=await response.json();if(data.error)message=data.error;}catch(_error){}
      throw new Error(message);
    }
    const file=await response.blob();
    const href=URL.createObjectURL(file);
    const anchor=document.createElement("a");
    anchor.href=href;
    anchor.download="Better-GroBro-Raw-MQTT-"+new Date().toISOString().replace(/[:.]/g,"-")+".jsonl";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(href),1000);
  }finally{
    button.disabled=false;
  }
}
async function downloadRawDumpArchive(){
  const button=document.getElementById("raw-dump-archive-download");
  button.disabled=true;
  try{
    const response=await fetch(apiUrl("api/raw-dump-archive"),{cache:"no-store"});
    if(!response.ok){
      let message=l({de:"Kein Raw MQTT Dump vorhanden.",en:"No raw MQTT dump available."});
      try{const data=await response.json();if(data.error)message=data.error;}catch(_error){}
      throw new Error(message);
    }
    const file=await response.blob();
    const href=URL.createObjectURL(file);
    const anchor=document.createElement("a");
    anchor.href=href;
    anchor.download="Better-GroBro-Raw-MQTT-Archiv-"+new Date().toISOString().replace(/[:.]/g,"-")+".zip";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(href),1000);
  }finally{
    button.disabled=false;
  }
}
async function downloadCloudTraffic(){
  const button=document.getElementById("cloud-traffic-download");
  button.disabled=true;
  try{
    const response=await fetch(apiUrl("api/cloud-traffic"),{cache:"no-store"});
    if(!response.ok){
      let message=l({de:"Keine NOAH-Aufzeichnung vorhanden. Bitte den passiven Register-Debugger unter Diagnose aktivieren.",en:"No NOAH capture available. Enable the passive register debugger in Diagnostics."});
      try{const data=await response.json();if(data.error)message=data.error;}catch(_error){}
      throw new Error(message);
    }
    const file=await response.blob();
    const href=URL.createObjectURL(file);
    const anchor=document.createElement("a");
    anchor.href=href;
    anchor.download="Better-GroBro-Cloud-Kommunikation-"+new Date().toISOString().replace(/[:.]/g,"-")+".zip";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(href),1000);
  }finally{
    button.disabled=false;
  }
}
async function clearDebugFiles(){
  const button=document.getElementById("debug-clear");
  if(!window.confirm(l({de:"Alle Debug-Aufzeichnungen löschen und das angezeigte Protokoll zurücksetzen?",en:"Delete all diagnostic captures and reset the displayed log?",fr:"Supprimer les captures de diagnostic et réinitialiser le journal affiché ?",es:"¿Eliminar las capturas de diagnóstico y restablecer el registro mostrado?",nl:"Alle diagnosebestanden wissen en het weergegeven logboek resetten?"})))return;
  button.disabled=true;
  try{
    const response=await fetch(apiUrl("api/debug-clear"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirm:true})});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error||"Debug cleanup failed");
    logLastText=null;
    logOutput.textContent="";
    document.getElementById("log-started").textContent=new Date(result.started_at).toLocaleString();
    showMessage("cloud-download-message",l({de:"Gelöschte Dateien: ",en:"Deleted files: ",fr:"Fichiers supprimés : ",es:"Archivos eliminados: ",nl:"Verwijderde bestanden: "})+result.deleted,"ok");
  }finally{button.disabled=false;}
}
async function loadLogs(){
  const output=logOutput;
  const r=await fetch(apiUrl("api/logs"),{cache:"no-store"});
  const out=await r.json();
  if(!r.ok)throw new Error(out.error||"Protokoll konnte nicht geladen werden");
  document.getElementById("log-started").textContent=out.started_at?new Date(out.started_at).toLocaleString():"–";
  const nextText=out.marker_found?(out.logs||l({de:"Keine Protokolleinträge seit dem Start.",en:"No log entries since startup.",fr:"Aucune entrée de journal depuis le démarrage.",es:"No hay entradas de registro desde el inicio.",nl:"Geen logboekvermeldingen sinds het starten."})):l({de:"Warte auf den aktuellen Protokollbeginn…",en:"Waiting for the current log session…",fr:"En attente du journal de la session actuelle…",es:"Esperando el registro de la sesión actual…",nl:"Wachten op het huidige logboek…"});
  if(nextText===logLastText)return;

  const followTail=logFollowTail;
  const currentScrollTop=output.scrollTop;
  output.textContent=nextText;
  logLastText=nextText;

  if(followTail){
    output.scrollTop=output.scrollHeight;
  }else{
    output.scrollTop=Math.min(currentScrollTop,Math.max(0,output.scrollHeight-output.clientHeight));
    logFollowTail=false;
  }
}
document.getElementById("log-refresh").addEventListener("click",()=>loadLogs().catch(showError));
document.getElementById("log-download").addEventListener("click",()=>downloadLogs().catch(showError));
document.getElementById("raw-dump-download").addEventListener("click",()=>downloadRawDump().catch(showError));
document.getElementById("raw-dump-archive-download").addEventListener("click",()=>downloadRawDumpArchive().catch(showError));
document.getElementById("cloud-traffic-download").addEventListener("click",()=>{document.getElementById("cloud-download-message").hidden=true;downloadCloudTraffic().catch(error=>showMessage("cloud-download-message",error.message||String(error),"error"));});
document.getElementById("debug-clear").addEventListener("click",()=>clearDebugFiles().catch(error=>showMessage("cloud-download-message",error.message||String(error),"error")));
const setupLabels={
  "setup-migrate":{de:"Gerät umstellen (experimentell)",en:"Migrate device (experimental)",fr:"Migrer l’appareil (expérimental)",es:"Migrar dispositivo (experimental)",nl:"Apparaat migreren (experimenteel)"},
  "setup-recover":{de:"Originaladresse wiederherstellen (experimentell)",en:"Restore original address (experimental)",fr:"Restaurer l’adresse initiale (expérimental)",es:"Restaurar dirección original (experimental)",nl:"Oorspronkelijk adres herstellen (experimenteel)"},
  "setup-serial-label":{de:"Seriennummer für Endpunktdiagnose",en:"Serial number for endpoint diagnostics",fr:"Numéro de série pour le diagnostic",es:"Número de serie para diagnóstico",nl:"Serienummer voor diagnose"},
  "setup-save-endpoint":{de:"Ursprünglichen Endpunkt sichern",en:"Save original endpoint",fr:"Sauvegarder le point de connexion initial",es:"Guardar conexión original",nl:"Oorspronkelijk endpoint opslaan"},
  "setup-local-check":{de:"Lokalen Endpunkt prüfen",en:"Check local endpoint",fr:"Vérifier la connexion locale",es:"Comprobar conexión local",nl:"Lokaal endpoint controleren"},
  "setup-title":{de:"Geräte automatisch suchen",en:"Discover devices",fr:"Rechercher les appareils",es:"Buscar dispositivos",nl:"Apparaten zoeken"},
  "setup-help":{de:"Nur lesende Suche im eigenen Growatt-Konto. Keine Geräteeinstellungen werden geändert.",en:"Read-only discovery in your own Growatt account. No device settings are changed.",fr:"Recherche en lecture seule dans votre compte Growatt. Aucun réglage modifié.",es:"Búsqueda de solo lectura en su cuenta Growatt. No se modifican ajustes.",nl:"Alleen-lezen zoeken in uw Growatt-account. Geen instellingen worden gewijzigd."},
  "setup-user-label":{de:"Benutzername",en:"Username",fr:"Identifiant",es:"Usuario",nl:"Gebruikersnaam"},
  "setup-pass-label":{de:"Passwort",en:"Password",fr:"Mot de passe",es:"Contraseña",nl:"Wachtwoord"},
  "setup-read-label":{de:"MQTT-Einstellungen prüfen (kann länger dauern)",en:"Check MQTT settings (may take longer)",fr:"Vérifier les paramètres MQTT (peut prendre plus de temps)",es:"Comprobar ajustes MQTT (puede tardar más)",nl:"MQTT-instellingen controleren (kan langer duren)"},
  "setup-report":{de:"Diagnosebericht herunterladen",en:"Download diagnostic report",fr:"Télécharger le rapport de diagnostic",es:"Descargar informe de diagnóstico",nl:"Diagnoserapport downloaden"},
  "setup-discover":{de:"Geräte suchen",en:"Discover devices",fr:"Rechercher",es:"Buscar",nl:"Zoeken"}
};
let setupReport=null;
async function endpointDiagnostic(action){
 const save=action==="prepare",write=action==="migrate"||action==="recover",cloud=save||action==="migrate";
 const serial=document.getElementById("setup-serial").value.trim();
 const user=document.getElementById("setup-user"),pass=document.getElementById("setup-pass");
 if(!/^[A-Za-z0-9]{6,40}$/.test(serial)||(cloud&&(!user.value||!pass.value))){
  showMessage("setup-endpoint-message",l({de:"Seriennummer und für die Sicherung Growatt-Zugangsdaten eingeben.",en:"Enter serial and, for backup, Growatt credentials.",fr:"Saisir le numéro de série et les identifiants Growatt pour la sauvegarde.",es:"Introduzca el número de serie y las credenciales Growatt para guardar.",nl:"Voer serienummer en voor de back-up Growatt-inloggegevens in."}),"error");return;
 }
 if(write){
  if(!window.confirm(serial+" — "+l({de:"Experimenteller Schreibzugriff auf Register 17. Das Gerät kann seine Verbindung verlieren. Nur fortfahren, wenn du die Adresse nötigenfalls manuell wiederherstellen kannst. Kein automatischer Wiederholungsversuch.",en:"Experimental register 17 write. The device may lose connectivity. Continue only if you can restore its address manually. No automatic retry.",fr:"Écriture expérimentale du registre 17. Risque de perte de connexion. Continuer uniquement si vous pouvez restaurer l’adresse manuellement. Aucun nouvel essai automatique.",es:"Escritura experimental del registro 17. El dispositivo puede perder la conexión. Continúe solo si puede restaurar la dirección manualmente. Sin reintentos automáticos.",nl:"Experimentele schrijfactie naar register 17. Het apparaat kan de verbinding verliezen. Ga alleen door als je het adres handmatig kunt herstellen. Geen automatische herhaling."})))return;
 }else if(!window.confirm(l({de:"Endpunkt ausschließlich lesend prüfen? Es werden keine Geräteparameter geändert.",en:"Run read-only endpoint diagnostics? No device settings are changed.",fr:"Lancer le diagnostic en lecture seule ? Aucun réglage modifié.",es:"¿Ejecutar diagnóstico de solo lectura? No se cambian ajustes.",nl:"Alleen-lezen diagnose uitvoeren? Geen instellingen gewijzigd."})))return;
 const buttons=["setup-save-endpoint","setup-local-check","setup-migrate","setup-recover","setup-discover"].map(id=>document.getElementById(id));
 buttons.forEach(b=>b.disabled=true);
 const payload={serial,confirm:true,experimental:write};
 if(cloud){payload.username=user.value;payload.password=pass.value;user.value="";pass.value="";}
 try{
  const response=await fetch(apiUrl("api/cloud-setup/"+action),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"endpoint"},body:JSON.stringify(payload),cache:"no-store"});
  const result=await response.json();
  if(write){
   if(!response.ok||result.write_attempted!==true)throw new Error("not_confirmed");
   showMessage("setup-endpoint-message",l({de:"Schreibversuch abgeschlossen, Erfolg nicht bestätigt. Verbindung und Register prüfen. Nicht wiederholen.",en:"Write attempt completed, success unverified. Check connection and registers. Do not retry.",fr:"Tentative terminée, succès non confirmé. Vérifier la connexion et les registres. Ne pas répéter.",es:"Intento terminado, éxito no confirmado. Compruebe conexión y registros. No repita.",nl:"Schrijfpoging afgerond, succes niet bevestigd. Controleer verbinding en registers. Niet herhalen."}));return;
  }
  if(!response.ok||result.prepared!==true)throw new Error("not_confirmed");
  showMessage("setup-endpoint-message",save?l({de:"Ursprünglicher Endpunkt gesichert. Keine Schreibzugriffe.",en:"Original endpoint saved. No writes.",fr:"Connexion initiale sauvegardée. Aucune écriture.",es:"Conexión original guardada. Sin escrituras.",nl:"Oorspronkelijk endpoint opgeslagen. Geen schrijfacties."}):l({de:"Lokaler Endpunkt stimmt mit dem gesicherten Ziel überein. Eine experimentelle Rückstellung ist separat möglich.",en:"Local endpoint matches the saved target. Experimental recovery is separately available.",fr:"Connexion locale conforme à la cible sauvegardée. Récupération expérimentale disponible séparément.",es:"Conexión local coincide con el destino guardado. Recuperación experimental disponible por separado.",nl:"Lokaal endpoint komt overeen met het opgeslagen doel. Experimenteel herstel is apart beschikbaar."}));
 }catch(_error){if(write){showMessage("setup-endpoint-message",l({de:"Schreibstatus unklar oder Vorgang blockiert. Gerät prüfen. Nicht wiederholen.",en:"Write status unclear or operation blocked. Check the device. Do not retry.",fr:"État d’écriture incertain ou opération bloquée. Vérifier l’appareil. Ne pas répéter.",es:"Estado incierto u operación bloqueada. Compruebe el dispositivo. No repita.",nl:"Schrijfstatus onzeker of geblokkeerd. Controleer het apparaat. Niet herhalen."}),"error");}else showMessage("setup-endpoint-message",l({de:"Endpunktdiagnose nicht bestätigt. Keine Änderungen am Gerät.",en:"Endpoint diagnostic not confirmed. No device changes.",fr:"Diagnostic non confirmé. Aucune modification.",es:"Diagnóstico no confirmado. Sin cambios.",nl:"Diagnose niet bevestigd. Geen apparaatwijzigingen."}),"error");}
 finally{buttons.forEach(b=>b.disabled=false);}
}
document.getElementById("setup-save-endpoint").addEventListener("click",()=>endpointDiagnostic("prepare"));
document.getElementById("setup-local-check").addEventListener("click",()=>endpointDiagnostic("local-check"));
document.getElementById("setup-migrate").addEventListener("click",()=>endpointDiagnostic("migrate"));
document.getElementById("setup-recover").addEventListener("click",()=>endpointDiagnostic("recover"));

document.getElementById("setup-report").addEventListener("click",()=>{
  if(!setupReport)return;
  const href=URL.createObjectURL(new Blob([JSON.stringify(setupReport,null,2)],{type:"application/json"}));
  const anchor=document.createElement("a");
  anchor.href=href;anchor.download="Better-GroBro-Cloud-Setup-"+new Date().toISOString().replace(/[:.]/g,"-")+".json";
  document.body.append(anchor);anchor.click();anchor.remove();
  setTimeout(()=>URL.revokeObjectURL(href),1000);
});
function translateSetup(){for(const [id,labels] of Object.entries(setupLabels))document.getElementById(id).textContent=l(labels);}
document.querySelector('[data-tab="cloud"]')?.addEventListener("click",translateSetup);
document.getElementById("setup-discover").addEventListener("click",async()=>{
  const button=document.getElementById("setup-discover"),user=document.getElementById("setup-user"),pass=document.getElementById("setup-pass"),result=document.getElementById("setup-result");
  if(!user.value||!pass.value)return;
  button.disabled=true;result.replaceChildren();setupReport=null;document.getElementById("setup-report").disabled=true;
  document.getElementById("setup-message").hidden=true;
  const body=JSON.stringify({username:user.value,password:pass.value,read_endpoints:document.getElementById("setup-read-endpoints").checked});
  pass.value="";user.value="";
  try{
    const response=await fetch(apiUrl("api/cloud-setup/discover"),{method:"POST",headers:{"Content-Type":"application/json","X-GroBro-Setup":"discover"},body,cache:"no-store"});
    const data=await response.json();
    if(data.report&&typeof data.report==="object"){setupReport=data.report;document.getElementById("setup-report").disabled=false;}
    if(!response.ok)throw new Error("discovery_failed");
    const statuses={
      already_known:l({de:"Bereits eingerichtet",en:"Already configured",fr:"Déjà configuré",es:"Ya configurado",nl:"Al ingesteld"}),
      candidate:l({de:"Neu",en:"New",fr:"Nouveau",es:"Nuevo",nl:"Nieuw"}),
      upstream_only:"Original GroBro",
      inverter_only:l({de:"Nur Wechselrichter",en:"Inverter only",fr:"Onduleur seul",es:"Solo inversor",nl:"Alleen omvormer"}),
      unsupported:l({de:"Unbekannt",en:"Unknown",fr:"Inconnu",es:"Desconocido",nl:"Onbekend"})
    };
    const endpoint=data.broker||{};
    const line=document.createElement("p");line.textContent="MQTT: "+(endpoint.ready?endpoint.host+":"+endpoint.port:l({de:"Nicht bestätigt",en:"Not confirmed",fr:"Non confirmé",es:"No confirmado",nl:"Niet bevestigd"}));result.append(line);
    const reasons={
      not_new_supported_device:{de:"Kein neues unterstütztes Gerät",en:"Not a new supported device",fr:"Appareil non nouveau ou non pris en charge",es:"Dispositivo no nuevo o no compatible",nl:"Geen nieuw ondersteund apparaat"},
      logger_identity_requires_validation:{de:"Datenlogger-Zuordnung prüfen",en:"Logger identity requires validation",fr:"Identité du datalogger à vérifier",es:"Verificar identidad del registrador",nl:"Dataloggeridentiteit controleren"},
      unverified_model:{de:"Modell nicht verifiziert",en:"Model not verified",fr:"Modèle non vérifié",es:"Modelo no verificado",nl:"Model niet geverifieerd"},
      incomplete_inventory:{de:"Unvollständige Geräteliste",en:"Incomplete inventory",fr:"Inventaire incomplet",es:"Inventario incompleto",nl:"Onvolledige inventaris"},
      broker_not_ready:{de:"Broker nicht bereit",en:"Broker not ready",fr:"Broker non prêt",es:"Broker no preparado",nl:"Broker niet gereed"},
      invalid_destination:{de:"Ungültiges Ziel",en:"Invalid destination",fr:"Destination invalide",es:"Destino no válido",nl:"Ongeldige bestemming"},
      readback_required:{de:"MQTT-Konfiguration nicht bestätigt",en:"MQTT settings not confirmed",fr:"Paramètres MQTT non confirmés",es:"Ajustes MQTT no confirmados",nl:"MQTT-instellingen niet bevestigd"},
      already_target:{de:"Bereits richtige Adresse",en:"Already at target",fr:"Destination déjà correcte",es:"Destino ya correcto",nl:"Bestemming al correct"},
      existing_nonstandard_destination:{de:"Abweichende bisherige Serveradresse",en:"Nonstandard current server",fr:"Serveur actuel non standard",es:"Servidor actual no estándar",nl:"Afwijkende huidige server"},
      non_atomic_port_change:{de:"Portwechsel nicht sicher möglich",en:"Port change not safe",fr:"Changement de port non sûr",es:"Cambio de puerto no seguro",nl:"Poortwijziging niet veilig"},
      live_validation_required:{de:"Praxistest erforderlich – keine Änderung",en:"Live validation required – no change",fr:"Validation réelle nécessaire – aucun changement",es:"Validación real necesaria – sin cambios",nl:"Praktijktest vereist – geen wijziging"}
    };
    for(const device of data.devices||[]){
      const row=document.createElement("p");row.textContent=[device.display_name,device.serial,statuses[device.status]||"–",...(device.inverter_models||[])].join(" · ");result.append(row);
      if(device.endpoint){
        const detail=document.createElement("p");detail.className="muted";detail.textContent="MQTT: "+device.endpoint.host+":"+device.endpoint.port;result.append(detail);
      }
      if(device.migration){
        const detail=document.createElement("p");detail.className="muted";
        const plan=device.migration;
        detail.textContent=(reasons[plan.reason]?l(reasons[plan.reason]):"–")+(plan.target?" · "+plan.target.host+":"+plan.target.port:"");
        result.append(detail);
      }
    }
    showMessage("setup-message",l({de:"Gefundene Geräte: ",en:"Devices found: ",fr:"Appareils trouvés : ",es:"Dispositivos encontrados: ",nl:"Gevonden apparaten: "})+(data.devices||[]).length);
  }catch(_error){showMessage("setup-message",l({de:"Growatt-Suche fehlgeschlagen.",en:"Growatt discovery failed.",fr:"Échec de la recherche Growatt.",es:"Error de búsqueda Growatt.",nl:"Growatt-zoekopdracht mislukt."}),"error");}
  finally{button.disabled=false;}
});
function showError(error){showMessage("config-message",error.message||String(error),"error");}
loadConfig().then(loadBatteries).then(loadOverviewLogs).catch(showError);
setInterval(()=>{
  const cloud=document.getElementById("tab-cloud");
  if(cloud&&cloud.classList.contains("active"))loadCloudStatus().catch(()=>{});
},1000);
setInterval(()=>{
  const overview=document.getElementById("tab-overview");
  if(overview&&overview.classList.contains("active")){
    loadBatteries().catch(()=>{});
    loadOverviewLogs().catch(()=>{});
  }
},5000);
</script>
</body>
</html>
"""



class _HeaderDeadlineReader:
    """Keep BufferedReader semantics while enforcing one total header deadline."""
    def __init__(self, stream, connection, timeout=10):
        self._stream = stream
        self._connection = connection
        self._deadline = time.monotonic() + timeout

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def readline(self, limit=-1):
        previous = self._connection.gettimeout()
        line = bytearray()
        peek = getattr(self._stream, "peek", None)
        try:
            while limit < 0 or len(line) < limit:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self._connection.settimeout(remaining)
                if peek is not None:
                    # Consume only this line from bytes already buffered. Body
                    # bytes remain in the same stream for the POST reader.
                    buffered = peek(1)
                    size = buffered.find(b"\n") + 1 or len(buffered)
                    if limit >= 0:
                        size = min(size, limit - len(line))
                    value = self._stream.read(size)
                else:
                    value = self._stream.read(1)
                if not value:
                    break
                line.extend(value)
                if value.endswith(b"\n"):
                    break
            return bytes(line)
        finally:
            self._connection.settimeout(previous)

def broker_failure_reason(exc):
    """Expose only allowlisted, non-secret setup failures."""
    return {
        "Other MQTT entities detected; keep external HA target": "shared_mqtt",
        "Publish a free device listener host port first": "port_required",
        "Explicit valid device serial allowlist required": "serials_required",
        "Explicit device serial allowlist required": "serials_required",
        "Original Home Assistant MQTT route not verified": "ha_route_unverified",
        "Active external HA broker required": "external_connection_required",
        "No verified retained entries found; no cleanup prepared": "discovery_missing",
        "Expected MQTT entity registry entries missing": "registry_incomplete",
    }.get(str(exc), "setup_blocked")


class BatteryIngressHandler(BaseHTTPRequestHandler):
    server_version = "BetterGroBroIngress/1.0"

    def setup(self):
        super().setup()
        self.rfile = _HeaderDeadlineReader(self.rfile, self.connection)

    def log_message(self, format, *args):  # noqa: A002
        LOG.debug("Ingress: " + format, *args)

    def _allowed(self) -> bool:
        return self.client_address[0] in _ALLOWED_CLIENTS

    def _send_body(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_raw_dump(self) -> None:
        """Download only the configured raw MQTT dump, never an arbitrary path."""
        try:
            options = get_addon_options()["options"]
            dump_dir = str(options.get("DUMP_DIR") or "/share/GroBro/dump")
        except (SupervisorConfigError, KeyError, TypeError, ValueError):
            self._send_json({"error": "Dump-Konfiguration konnte nicht geladen werden"}, HTTPStatus.BAD_GATEWAY)
            return

        root = os.path.realpath(dump_dir)
        path = os.path.realpath(os.path.join(root, "messages.jsonl"))
        if os.path.commonpath((root, path)) != root or not os.path.isfile(path):
            self._send_json({"error": "Noch kein Raw MQTT Dump vorhanden"}, HTTPStatus.NOT_FOUND)
            return

        headers_sent = False
        try:
            with open(path, "rb") as source:
                length = os.fstat(source.fileno()).st_size
                if length <= 0:
                    self._send_json({"error": "Raw MQTT Dump ist noch leer"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Disposition", 'attachment; filename="Better-GroBro-Raw-MQTT.jsonl"')
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                headers_sent = True
                remaining = length
                while remaining:
                    chunk = source.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except OSError as exc:
            LOG.warning("Could not read raw MQTT dump (%s)", type(exc).__name__)
            if headers_sent:
                self.close_connection = True
            else:
                self._send_json({"error": "Raw MQTT Dump konnte nicht gelesen werden"}, HTTPStatus.BAD_GATEWAY)

    def _send_raw_dump_archive(self) -> None:
        """Export the current JSONL and its three rotation backups as one ZIP."""
        try:
            options = get_addon_options()["options"]
            root = os.path.realpath(str(options.get("DUMP_DIR") or "/share/GroBro/dump"))
        except (SupervisorConfigError, KeyError, TypeError, ValueError):
            self._send_json({"error": "Dump-Konfiguration konnte nicht geladen werden"}, HTTPStatus.BAD_GATEWAY)
            return

        names = ("messages.jsonl.3", "messages.jsonl.2", "messages.jsonl.1", "messages.jsonl")
        paths = []
        for name in names:
            path = os.path.realpath(os.path.join(root, name))
            if os.path.commonpath((root, path)) != root:
                continue
            if os.path.isfile(path):
                paths.append((name, path))
        if not paths:
            self._send_json({"error": "Noch kein Raw MQTT Dump vorhanden"}, HTTPStatus.NOT_FOUND)
            return

        headers_sent = False
        try:
            # Disk-backed temporary file: no 40 MB HTTP/ZIP payload in RAM.
            with tempfile.TemporaryFile() as archive:
                archived_files = 0
                with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zipped:
                    for name, path in paths:
                        try:
                            with open(path, "rb") as source, zipped.open(name, "w") as target:
                                # Keep the snapshot to the size observed at open.
                                remaining = os.fstat(source.fileno()).st_size
                                while remaining:
                                    block = source.read(min(65536, remaining))
                                    if not block:
                                        break
                                    target.write(block)
                                    remaining -= len(block)
                            archived_files += 1
                        except FileNotFoundError:
                            # Rotation can remove an older backup between the
                            # directory scan and opening the file.
                            LOG.info("Raw MQTT dump segment rotated during ZIP export: %s", name)
                if not archived_files:
                    self._send_json({"error": "Noch kein Raw MQTT Dump vorhanden"}, HTTPStatus.NOT_FOUND)
                    return
                length = archive.tell()
                archive.seek(0)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="Better-GroBro-Raw-MQTT-Archiv.zip"')
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                headers_sent = True
                while True:
                    chunk = archive.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except OSError as exc:
            LOG.warning("Could not export raw MQTT dump archive (%s)", type(exc).__name__)
            if headers_sent:
                self.close_connection = True
            else:
                self._send_json({"error": "Raw MQTT Dump-Archiv konnte nicht erstellt werden"}, HTTPStatus.BAD_GATEWAY)

    def _send_cloud_traffic(self) -> None:
        """Export passive NOAH traffic and its rotation backups as one ZIP."""
        try:
            options = get_addon_options()["options"]
            root = os.path.realpath(str(options.get("REGISTER_DEBUG_DIR") or "/share/GroBro/register_debug"))
        except (SupervisorConfigError, KeyError, TypeError, ValueError):
            self._send_json({"error": "Register-Debug-Konfiguration konnte nicht geladen werden"}, HTTPStatus.BAD_GATEWAY)
            return

        names = ("noah_mqtt_traffic.jsonl.3", "noah_mqtt_traffic.jsonl.2", "noah_mqtt_traffic.jsonl.1", "noah_mqtt_traffic.jsonl")
        paths = []
        for name in names:
            path = os.path.realpath(os.path.join(root, name))
            if os.path.commonpath((root, path)) != root:
                continue
            if os.path.isfile(path):
                paths.append((name, path))
        if not paths:
            self._send_json({"error": "Noch keine NOAH-Aufzeichnung vorhanden. Passiven Register-Debugger unter Diagnose aktivieren."}, HTTPStatus.NOT_FOUND)
            return

        headers_sent = False
        try:
            # Disk-backed temporary file: no 40 MB HTTP/ZIP payload in RAM.
            with tempfile.TemporaryFile() as archive:
                archived_files = 0
                with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zipped:
                    for name, path in paths:
                        try:
                            with open(path, "rb") as source, zipped.open(name, "w") as target:
                                # Keep the snapshot to the size observed at open.
                                remaining = os.fstat(source.fileno()).st_size
                                while remaining:
                                    block = source.read(min(65536, remaining))
                                    if not block:
                                        break
                                    target.write(block)
                                    remaining -= len(block)
                            archived_files += 1
                        except FileNotFoundError:
                            # Rotation can remove an older backup between the
                            # directory scan and opening the file.
                            LOG.info("NOAH capture segment rotated during ZIP export: %s", name)
                if not archived_files:
                    self._send_json({"error": "Noch keine NOAH-Aufzeichnung vorhanden. Passiven Register-Debugger unter Diagnose aktivieren."}, HTTPStatus.NOT_FOUND)
                    return
                length = archive.tell()
                archive.seek(0)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="Better-GroBro-Cloud-Kommunikation.zip"')
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                headers_sent = True
                while True:
                    chunk = archive.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except OSError as exc:
            LOG.warning("Could not export NOAH traffic archive (%s)", type(exc).__name__)
            if headers_sent:
                self.close_connection = True
            else:
                self._send_json({"error": "NOAH-Kommunikationsarchiv konnte nicht erstellt werden"}, HTTPStatus.BAD_GATEWAY)

    def _send_json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self._send_body(body, "application/json; charset=utf-8", status)

    def _send_html(self) -> None:
        self._send_body(_INDEX_HTML.encode(), "text/html; charset=utf-8")

    def _reject_untrusted_client(self) -> bool:
        if self._allowed():
            return False
        LOG.warning("Rejected non-Ingress web request from %s", self.client_address[0])
        self.send_error(HTTPStatus.FORBIDDEN)
        return True

    def do_GET(self) -> None:  # noqa: N802
        if self._reject_untrusted_client():
            return
        path = urlsplit(self.path).path.rstrip("/")
        if path.endswith("/api/broker-migration/status"):
            from grobro.broker.migration_runtime import migration_status
            try:
                result = migration_status()
            except (OSError, ValueError, KeyError, TypeError):
                self._send_json({"error": "Migration status unavailable"}, HTTPStatus.CONFLICT)
                return
            self._send_json(result)
            return
        if path.endswith("/api/broker-auto"):
            from grobro.broker.auto import onboarding_status
            self._send_json(onboarding_status())
            return
        if path.endswith("/api/broker-status"):
            from grobro.broker.status import snapshot
            self._send_json(snapshot())
            return
        if path.endswith("/api/cloud-status"):
            from grobro.grobro.client import _current_cloud_policy
            self._send_json(cloud_status_snapshot(enabled=_current_cloud_policy().enabled))
            return
        if path.endswith("/api/state"):
            state = load_battery_ui_state()
            state["inventory"] = get_device_inventory()
            self._send_json(state)
            return
        if path.endswith("/api/config"):
            try:
                self._send_json(get_addon_options())
            except SupervisorConfigError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return
        if path.endswith("/api/logs"):
            try:
                self._send_json(get_current_process_logs())
            except SupervisorConfigError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
            return
        if path.endswith("/api/cloud-traffic"):
            self._send_cloud_traffic()
            return
        if path.endswith("/api/raw-dump-archive"):
            self._send_raw_dump_archive()
            return
        if path.endswith("/api/raw-dump"):
            self._send_raw_dump()
            return
        if path in {"", "/"} or "/api/hassio_ingress/" in path:
            self._send_html()
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _read_json_body(self) -> dict | None:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"error": "Ungültige Anfrage"}, HTTPStatus.BAD_REQUEST)
            return None
        if content_length <= 0 or content_length > 65536:
            self._send_json({"error": "Ungültige Anfragegröße"}, HTTPStatus.BAD_REQUEST)
            return None
        previous_timeout = self.connection.gettimeout()
        self.connection.settimeout(30)
        try:
            deadline = time.monotonic() + 30
            remaining = content_length
            chunks = []
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    raise TimeoutError()
                self.connection.settimeout(budget)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    raise ValueError("Incomplete request body")
                chunks.append(chunk)
                remaining -= len(chunk)
            payload = json.loads(b"".join(chunks))
        except TimeoutError:
            self.close_connection = True
            self._send_json({"error": "Ungültige Anfrage"}, HTTPStatus.REQUEST_TIMEOUT)
            return None
        except (ValueError, UnicodeDecodeError, RecursionError):
            self._send_json({"error": "Ungültiges JSON"}, HTTPStatus.BAD_REQUEST)
            return None
        finally:
            self.connection.settimeout(previous_timeout)
        if not isinstance(payload, dict):
            self._send_json({"error": "Ungültige Anfrage"}, HTTPStatus.BAD_REQUEST)
            return None
        return payload

    def do_POST(self) -> None:  # noqa: N802
        if self._reject_untrusted_client():
            return
        path = urlsplit(self.path).path.rstrip("/")
        payload = self._read_json_body()
        if payload is None:
            return

        if path.endswith(("/api/source-transition/activate", "/api/source-transition/rollback")):
            if self.headers.get("X-GroBro-Setup") != "broker" or self.headers.get_content_type() != "application/json" or payload.get("confirm") is not True:
                self._send_json({"error": "Confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Setup already running"}, HTTPStatus.CONFLICT)
                return
            try:
                from grobro.broker.source_transition import activate_device_broker, restore_external_device_broker
                action = activate_device_broker if path.endswith("/activate") else restore_external_device_broker
                result = action(confirmed=True)
                self._send_json(result)
                if result.get("restart_required"):
                    schedule_restart()
            except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
                self._send_json({"error": "Source transition not confirmed", "reason": broker_failure_reason(exc)}, HTTPStatus.CONFLICT)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith(("/api/broker-migration/prepare", "/api/broker-migration/verify", "/api/broker-migration/activate", "/api/broker-migration/rollback", "/api/broker-migration/preview", "/api/broker-migration/switch")):
            if self.headers.get("X-GroBro-Setup") != "broker" or self.headers.get_content_type() != "application/json" or payload.get("confirm") is not True:
                self._send_json({"error": "Confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Setup already running"}, HTTPStatus.CONFLICT)
                return
            try:
                from grobro.broker.internal_transition import prepare_internal_transition, verify_internal_telemetry, change_internal_transition, preview_internal_cleanup, switch_ha_broker
                if path.endswith("/switch"):
                    result = switch_ha_broker(target=payload.get("target"), confirmed=True)
                elif path.endswith("/prepare"):
                    result = prepare_internal_transition(confirmed=True)
                elif path.endswith("/verify"):
                    result = verify_internal_telemetry()
                elif path.endswith("/preview"):
                    result = preview_internal_cleanup()
                else:
                    result = change_internal_transition(target="builtin" if path.endswith("/activate") else "external", confirmed=True)
                self._send_json(result)
                if result.get("restart_required"):
                    schedule_restart()
            except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
                self._send_json({"error": "Migration not confirmed", "reason": broker_failure_reason(exc)}, HTTPStatus.CONFLICT)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith(("/api/broker-auto/apply", "/api/broker-auto/register")):
            if self.headers.get("X-GroBro-Setup") != "broker" or self.headers.get_content_type() != "application/json" or payload.get("confirm") is not True:
                self._send_json({"error": "Confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Setup already running"}, HTTPStatus.CONFLICT)
                return
            try:
                if path.endswith("/apply"):
                    from grobro.broker.auto import apply_new_install_recommendation
                    self._send_json(apply_new_install_recommendation(confirmed=True))
                    schedule_restart()
                else:
                    from grobro.broker.ha_broker import internal_credentials
                    from grobro.broker.status import snapshot
                    from grobro.broker.supervisor_service import register_internal_service
                    status = snapshot()
                    ready = status["target_mode"] == "builtin" and status["target_connected"]
                    result = register_internal_service(confirmed=True, broker_ready=ready, credentials=internal_credentials())
                    self._send_json(result)
            except (SupervisorConfigError, ValueError, OSError, TypeError):
                self._send_json({"error": "Broker setup not confirmed"}, HTTPStatus.CONFLICT)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith(("/api/cloud-setup/prepare", "/api/cloud-setup/local-check", "/api/cloud-setup/migrate", "/api/cloud-setup/recover")):
            if self.headers.get("X-GroBro-Setup") != "endpoint" or self.headers.get_content_type() != "application/json" or payload.get("confirm") is not True:
                self._send_json({"error": "Confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            writing = path.endswith(("/migrate", "/recover"))
            if writing and payload.get("experimental") is not True:
                self._send_json({"error": "Experimental write confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            serial = payload.get("serial")
            from grobro.cloud_setup.portal import SERIAL
            if not isinstance(serial, str) or not SERIAL.fullmatch(serial):
                self._send_json({"error": "Invalid serial"}, HTTPStatus.BAD_REQUEST)
                return
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Setup already running"}, HTTPStatus.CONFLICT)
                return
            try:
                if path.endswith(("/prepare", "/migrate")):
                    from grobro.cloud_setup.endpoint_journal import prepare_cloud_endpoint, execute_cloud_endpoint
                    username, password = payload.get("username"), payload.get("password")
                    if not isinstance(username, str) or not isinstance(password, str) or not 1 <= len(username) <= 256 or not 1 <= len(password) <= 1024:
                        raise ValueError("Invalid credentials")
                    action = execute_cloud_endpoint if writing else prepare_cloud_endpoint
                    result = action(username, password, serial, confirmed=True)
                elif writing:
                    from grobro.broker.status import local_recovery_execute
                    result = local_recovery_execute(serial)
                else:
                    from grobro.broker.status import local_recovery_preflight
                    result = local_recovery_preflight(serial)
                self._send_json(result)
            except (RuntimeError, ValueError, OSError, TypeError, KeyError):
                self._send_json({"error": "Endpoint operation not confirmed", "write_status_unknown": writing}, HTTPStatus.CONFLICT)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith("/api/cloud-setup/discover"):
            if self.headers.get("X-GroBro-Setup") != "discover" or self.headers.get_content_type() != "application/json":
                self._send_json({"error": "Invalid setup request"}, HTTPStatus.BAD_REQUEST)
                return
            username, password = payload.get("username"), payload.get("password")
            if not isinstance(username, str) or not isinstance(password, str) or not 1 <= len(username) <= 256 or not 1 <= len(password) <= 1024:
                self._send_json({"error": "Invalid credentials"}, HTTPStatus.BAD_REQUEST)
                return
            from grobro.cloud_setup.discovery import discover_account
            from grobro.cloud_setup.endpoint import discover_broker_endpoint
            from grobro.cloud_setup.portal import PortalError
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Discovery already running"}, HTTPStatus.CONFLICT)
                return
            try:
                read_endpoints = payload.get("read_endpoints") is True
                broker = discover_broker_endpoint()
                devices = discover_account(username, password, read_endpoints=read_endpoints)
                if read_endpoints:
                    from grobro.cloud_setup.migration import plan_migration
                    for device in devices:
                        device["migration"] = plan_migration(device, device.get("endpoint"), broker)
                from grobro.cloud_setup.report import build_report
                report = build_report(devices, broker, read_endpoints=read_endpoints)
                self._send_json({"devices": devices, "broker": broker, "report": report})
            except (PortalError, OSError, TypeError, ValueError):
                self._send_json({"error": "Growatt discovery failed", "report": {"schema": 1, "discovery_success": False, "error": "discovery_failed", "writes_performed": False}}, HTTPStatus.BAD_GATEWAY)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith("/api/debug-clear"):
            if payload.get("confirm") is not True:
                self._send_json({"error": "Confirmation required"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                from grobro.grobro.diagnostic_io import clear_debug_files
                options = get_addon_options()["options"]
                deleted = clear_debug_files(options)
                started_at = reset_process_log_view()
            except (OSError, SupervisorConfigError, KeyError, TypeError, ValueError):
                LOG.warning("Could not clear diagnostic files", exc_info=True)
                self._send_json({"error": "Debug-Dateien konnten nicht vollständig gelöscht werden"}, HTTPStatus.BAD_GATEWAY)
                return
            self._send_json({"ok": True, "deleted": deleted, "started_at": started_at})
            return

        if path.endswith("/api/config"):
            if not _CLOUD_SETUP_LOCK.acquire(blocking=False):
                self._send_json({"error": "Broker setup already running"}, HTTPStatus.CONFLICT)
                return
            try:
                options = payload.get("options")
                if not isinstance(options, dict):
                    raise SupervisorConfigError("Ungültige Optionen")
                save_addon_options(options, allow_mode_transition=False)
                self._send_json({"ok": True, "restart": True})
                schedule_restart()
            except SupervisorConfigError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            finally:
                _CLOUD_SETUP_LOCK.release()
            return

        if path.endswith("/api/assignments"):
            try:
                device_id = str(payload["device_id"]).strip()
                assignments = payload["assignments"]
                if not device_id or not isinstance(assignments, dict):
                    raise ValueError
                for slot in ("2", "3", "4"):
                    value = assignments.get(slot, AUTO_ASSIGNMENT)
                    if (
                        value not in {AUTO_ASSIGNMENT, EMPTY_ASSIGNMENT}
                        and not _is_plausible_serial(str(value))
                    ):
                        raise ValueError
                save_manual_assignments(device_id, assignments)
            except OSError:
                LOG.exception("Could not persist manual battery assignment")
                self._send_json({"error": "Ungültige Batterie-Zuordnung"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            except (KeyError, TypeError, ValueError):
                self._send_json(
                    {"error": "Ungültige Batterie-Zuordnung"},
                    HTTPStatus.BAD_REQUEST,
                )
                return
            self._send_json({"ok": True})
            return

        self.send_error(HTTPStatus.NOT_FOUND)



class BoundedIngressServer(ThreadingHTTPServer):
    """Bound request threads and incomplete headers without blocking accept."""
    daemon_threads = True

    def __init__(self, *args, max_requests: int = 8, **kwargs):
        self._request_slots = threading.BoundedSemaphore(max_requests)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            try:
                request.settimeout(0.25)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            request.settimeout(10)
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()

def start_battery_ingress_server(port: int = INGRESS_PORT) -> ThreadingHTTPServer:
    """Start the local Ingress HTTP service in a daemon thread."""
    import threading

    server = BoundedIngressServer(("0.0.0.0", port), BatteryIngressHandler)
    try:
        thread = threading.Thread(
            target=server.serve_forever,
            name="battery-ingress",
            daemon=True,
        )
        thread.start()
    except Exception:
        server.server_close()
        raise
    LOG.info("Battery assignment page is ready")
    return server
