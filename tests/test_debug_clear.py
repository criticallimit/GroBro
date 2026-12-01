import json
import urllib.request
import urllib.error

import pytest

from grobro.grobro import diagnostic_io, register_debug
from grobro.ha import battery_ingress, supervisor_config


def test_clear_only_known_files(tmp_path, monkeypatch):
    monkeypatch.setattr(register_debug, "_LAST_VALUES", {"old": 1})
    monkeypatch.setattr(register_debug, "_LAST_BLOCK_VALUES", {"old": b"x"})
    raw = tmp_path / "raw"
    reg = tmp_path / "register"
    raw.mkdir()
    reg.mkdir()
    paths = [(raw, "messages.jsonl"), (reg, "registers.jsonl"),
             (reg, "noah_mqtt_traffic.jsonl")]
    for directory, name in paths:
        for i in range(4):
            (directory / (name if not i else f"{name}.{i}")).write_text("old")
    keep = reg / "config.json"
    keep.write_text("protected")
    target = tmp_path / "other.json"
    target.write_text("protected")
    (raw / "messages.jsonl.4").symlink_to(target)
    options = {"DUMP_DIR": str(raw), "REGISTER_DEBUG_DIR": str(reg)}
    assert diagnostic_io.clear_debug_files(options) == 12
    assert keep.read_text() == target.read_text() == "protected"
    assert register_debug._LAST_VALUES == register_debug._LAST_BLOCK_VALUES == {}
    assert diagnostic_io.clear_debug_files(options) == 0


def test_reset_log_view_never_restores_previous_entries(monkeypatch, capsys):
    for name in ("_PROCESS_LOG_MARKER", "_PROCESS_STARTED_AT", "_LOG_SESSION_RESET"):
        monkeypatch.setattr(supervisor_config, name, getattr(supervisor_config, name))
    old_marker = supervisor_config._PROCESS_LOG_MARKER
    raw = [f"--- {old_marker} ---\nold entry\n"]
    monkeypatch.setattr(supervisor_config, "_supervisor_text_request", lambda path: raw[0])
    started = supervisor_config.reset_process_log_view()
    marker = supervisor_config._PROCESS_LOG_MARKER
    assert marker != old_marker
    assert marker in capsys.readouterr().out
    assert supervisor_config.get_current_process_logs()["logs"] == ""
    raw[0] += f"--- {marker} ---\nnew entry\n"
    result = supervisor_config.get_current_process_logs()
    assert result["logs"] == "new entry\n"
    assert result["started_at"] == started


def test_ingress_cleanup_requires_confirmation(tmp_path, monkeypatch):
    options = {"DUMP_DIR": str(tmp_path), "REGISTER_DEBUG_DIR": str(tmp_path)}
    file = tmp_path / "messages.jsonl"
    file.write_text("old")
    monkeypatch.setattr(battery_ingress, "get_addon_options", lambda: {"options": options})
    monkeypatch.setattr(battery_ingress, "reset_process_log_view", lambda: "2026-12-01T12:00:00+01:00")
    server = battery_ingress.start_battery_ingress_server(0)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/debug-clear"
        def request(confirm):
            return urllib.request.Request(url, data=json.dumps({"confirm": confirm}).encode(),
                                          headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request(False), timeout=3)
        assert error.value.code == 400
        assert file.exists()
        with urllib.request.urlopen(request(True), timeout=3) as response:
            result = json.load(response)
        assert result["deleted"] == 1
        assert result["started_at"]
        assert not file.exists()
    finally:
        server.shutdown()
        server.server_close()
