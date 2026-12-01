"""Regression tests for authenticated endpoint preparation; never write devices."""
import json
from contextlib import contextmanager
from unittest.mock import Mock
import pytest
from grobro.cloud_setup import endpoint_journal as journal

SERIAL = "0PVP123456"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVICE_BROKER_ALLOW", SERIAL)
    broker = {"ready": True, "host": "192.168.1.10", "port": 7006}
    device = {"serial": SERIAL, "device_type": "61", "firmware": "test-fw"}
    portal = Mock()
    portal.list_devices.return_value = [device]
    portal.read_endpoint.return_value = {"host": "mqtt.growatt.com", "port": 7006}
    @contextmanager
    def session(username, password):
        yield portal
    monkeypatch.setattr(journal, "portal_session", session)
    monkeypatch.setattr(journal, "known_local_serials", lambda: set())
    monkeypatch.setattr(journal, "discover_broker_endpoint", lambda: dict(broker))
    return broker, portal, tmp_path


def prepare(env):
    return journal.prepare_cloud_endpoint("private-user", "private-password", SERIAL,
                                          confirmed=True, directory=env[2])


def test_original_endpoint_saved_without_credentials(env):
    broker, portal, root = env
    result = prepare(env)
    path = root / (SERIAL + ".json")
    raw = path.read_text()
    record = json.loads(raw)
    assert record["previous"] == {"host": "mqtt.growatt.com", "port": 7006}
    assert record["target"] == {"host": broker["host"], "port": 7006}
    assert result["write_allowed"] is False
    assert record["writes_performed"] is False
    assert "private-user" not in raw and "private-password" not in raw
    assert path.stat().st_mode & 0o077 == 0
    assert [call[0] for call in portal.method_calls] == ["list_devices", "read_endpoint"]


def test_backup_never_overwritten(env):
    prepare(env)
    path = env[2] / (SERIAL + ".json")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        prepare(env)
    assert path.read_bytes() == before


@pytest.mark.parametrize("failure", ["not_ready", "different_port", "custom_host", "foreign", "known_local"])
def test_ineligible_device_never_saved(env, monkeypatch, failure):
    broker, portal, root = env
    if failure == "not_ready":
        broker["ready"] = False
    elif failure == "different_port":
        broker["port"] = 17006
    elif failure == "custom_host":
        portal.read_endpoint.return_value["host"] = "custom.local"
    elif failure == "foreign":
        portal.list_devices.return_value = []
    else:
        monkeypatch.setattr(journal, "known_local_serials", lambda: {SERIAL})
    with pytest.raises(ValueError):
        prepare(env)
    assert not list(root.glob("*.json"))


def test_confirmation_required(env):
    with pytest.raises(ValueError):
        journal.prepare_cloud_endpoint("user", "password", SERIAL, directory=env[2])
    env[1].list_devices.assert_not_called()


def test_recovery_plan_without_cloud(env, monkeypatch):
    prepare(env)
    def unavailable(*a, **k):
        pytest.fail("Recovery plan must not require cloud access")
    monkeypatch.setattr(journal, "portal_session", unavailable)
    result = journal.read_recovery_plan(SERIAL, directory=env[2])
    assert result["previous"]["host"] == "mqtt.growatt.com"
    assert result["operations"] == [{"register": 17, "value": "mqtt.growatt.com"}]
    assert result["write_allowed"] is False
    assert result["local_recovery_verified"] is False


@pytest.mark.parametrize("field,value", [
    ("serial", "0PVP999999"), ("family", "nexa"),
    ("previous", {"host": "foreign.example", "port": 7006}),
    ("target", {"host": "192.168.1.10", "port": 1883}),
    ("target", {"host": "8.8.8.8", "port": 7006}),
])
def test_invalid_recovery_record_blocked(env, field, value):
    prepare(env)
    path = env[2] / (SERIAL + ".json")
    record = json.loads(path.read_text())
    record[field] = value
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        journal.read_recovery_plan(SERIAL, directory=env[2])


def migrate(env, confirmed=True):
    return journal.execute_cloud_endpoint("private-user", "private-password", SERIAL,
                                          confirmed=confirmed, directory=env[2])


def test_migration_writes_only_saved_endpoint_once(env):
    prepare(env)
    broker, portal, root = env
    before = (root / (SERIAL + ".json")).read_bytes()
    def dispatch(serial, host, *, confirmed):
        assert (root / (SERIAL + ".migration.attempt")).is_file()
        assert (serial, host, confirmed) == (SERIAL, broker["host"], True)
        return True
    portal.write_lan_endpoint_once.side_effect = dispatch
    result = migrate(env)
    assert result == {"stage": "awaiting_local_readback", "dispatch_accepted": True,
                      "migration_verified": False, "write_attempted": True, "retry_allowed": False}
    assert (root / (SERIAL + ".json")).read_bytes() == before
    with pytest.raises(ValueError):
        migrate(env)
    portal.write_lan_endpoint_once.assert_called_once()


@pytest.mark.parametrize("failure", ["not_confirmed", "no_backup", "foreign", "known_local", "changed_host", "changed_port", "changed_firmware", "changed_broker", "missing_firmware"])
def test_migration_preconditions_block_write(env, monkeypatch, failure):
    broker, portal, root = env
    if failure != "no_backup":
        prepare(env)
    if failure == "foreign":
        portal.list_devices.return_value = []
    elif failure == "known_local":
        monkeypatch.setattr(journal, "known_local_serials", lambda: {SERIAL})
    elif failure == "changed_host":
        portal.read_endpoint.return_value["host"] = "custom.local"
    elif failure == "changed_port":
        portal.read_endpoint.return_value["port"] = 1883
    elif failure in {"changed_firmware", "missing_firmware"}:
        portal.list_devices.return_value[0]["firmware"] = "other" if failure == "changed_firmware" else ""
    elif failure == "changed_broker":
        broker["host"] = "192.168.1.11"
    with pytest.raises(ValueError):
        migrate(env, confirmed=failure != "not_confirmed")
    portal.write_lan_endpoint_once.assert_not_called()
    assert not list(root.glob("*.attempt"))


@pytest.mark.parametrize("answer", [False, RuntimeError("timeout")])
def test_uncertain_cloud_write_not_retried(env, answer):
    prepare(env)
    portal = env[1]
    if isinstance(answer, Exception):
        portal.write_lan_endpoint_once.side_effect = answer
    else:
        portal.write_lan_endpoint_once.return_value = answer
    result = migrate(env)
    assert result["stage"] == "dispatch_unconfirmed"
    assert result["migration_verified"] is False
    assert result["retry_allowed"] is False
    with pytest.raises(ValueError):
        migrate(env)
    portal.write_lan_endpoint_once.assert_called_once()


def test_reservation_survives_repeat_calls(env):
    prepare(env)
    journal.reserve_endpoint_attempt(SERIAL, "migration", directory=env[2])
    with pytest.raises(FileExistsError):
        journal.reserve_endpoint_attempt(SERIAL, "migration", directory=env[2])
    journal.reserve_endpoint_attempt(SERIAL, "recovery", directory=env[2])
    with pytest.raises(FileExistsError):
        journal.reserve_endpoint_attempt(SERIAL, "recovery", directory=env[2])


def test_migration_requires_running_allowlist(env, monkeypatch):
    prepare(env)
    monkeypatch.setenv("DEVICE_BROKER_ALLOW", "0PVP999999")
    with pytest.raises(ValueError, match="not admitted"):
        migrate(env)
    env[1].write_lan_endpoint_once.assert_not_called()
