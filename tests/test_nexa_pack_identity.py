"""NEXA pack identity as observed in upstream issue #257."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from grobro.ha.battery_position import prepare_nexa_battery_payload
from grobro.ha.sensor_cache import merge_state
from grobro.model.growatt_registers import KNOWN_NEXA_REGISTERS


@pytest.mark.parametrize("slot, register", [(1, 21), (2, 33), (3, 45), (4, 57)])
def test_nexa_serial_register(slot, register):
    entry = KNOWN_NEXA_REGISTERS.input_registers[f"battery{slot}Serial"]
    assert entry.growatt.position.register_no == register
    assert entry.growatt.position.size == 16
    assert entry.homeassistant.publish is True
    assert entry.growatt.data.parse(b"0PVP000PACKA001\x00") == "0PVP000PACKA001"
    assert entry.growatt.data.parse(bytes(16)) == ""


NEXA = "0HVR000TEST0257"
PACK_A = "0PVP000PACKA001"
PACK_B = "0PVP000PACKB002"


def test_nexa_count_change_never_reassigns_old_serial_to_new_measurements():
    client = SimpleNamespace(_battery_position_maps={})
    initial = {"batteryPackageQuantity": 3, "battery1Serial": NEXA,
               "battery2Serial": PACK_A, "battery2Soc": 17,
               "battery3Serial": PACK_B, "battery3Soc": 48}
    transition = {"batteryPackageQuantity": 2, "battery1Serial": NEXA,
                  "battery2Serial": PACK_A, "battery2Soc": 48}
    settled = dict(transition, battery2Serial=PACK_B, battery2Soc=0)
    with patch("grobro.ha.battery_position._manual_positions", return_value={}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ), patch("grobro.ha.battery_position._save_all_positions"):
        result, highest, strict = prepare_nexa_battery_payload(client, NEXA, initial, use_stable_auto=True)
        assert strict and highest == 3 and result["battery2Soc"] == 17
        result, _, _ = prepare_nexa_battery_payload(client, NEXA, transition, use_stable_auto=True)
        assert "battery2Soc" not in result and "battery3Soc" not in result
        result, highest, _ = prepare_nexa_battery_payload(client, NEXA, settled, use_stable_auto=True)
        assert highest == 3 and result["battery3Soc"] == 0
        assert result["battery3Serial"] == PACK_B and "battery2Soc" not in result
        returning = dict(initial, battery2Serial=PACK_B, battery2Soc=49,
                         battery3Serial=PACK_A, battery3Soc=18)
        result, _, _ = prepare_nexa_battery_payload(client, NEXA, returning, use_stable_auto=True)
        assert "battery2Soc" not in result
        result, _, _ = prepare_nexa_battery_payload(client, NEXA, returning, use_stable_auto=True)
        assert result["battery2Soc"] == 18 and result["battery3Soc"] == 49


def test_nexa_manual_assignment_uses_full_serial():
    client = SimpleNamespace(_battery_position_maps={})
    frame = {"batteryPackageQuantity": 3, "battery1Serial": NEXA,
             "battery2Serial": PACK_A, "battery2Soc": 17,
             "battery3Serial": PACK_B, "battery3Soc": 48}
    with patch("grobro.ha.battery_position._manual_positions", return_value={NEXA: {2: PACK_B, 3: PACK_A}}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ):
        result, highest, strict = prepare_nexa_battery_payload(client, NEXA, frame, use_stable_auto=False)
    assert strict and highest == 3
    assert result["battery2Serial"] == PACK_B and result["battery2Soc"] == 48
    assert result["battery3Serial"] == PACK_A and result["battery3Soc"] == 17


def test_nexa_strict_slots_do_not_backfill_or_treat_live_zero_as_missing():
    client = SimpleNamespace(_persistent_sensor_cache={
        NEXA: {"max_bat": 3, "values": {
            "battery2Soc": {"value": 17, "observed_at": 1000},
            "battery3Soc": {"value": 48, "observed_at": 1000},
        }},
    })
    with patch("grobro.ha.sensor_cache.time.time", return_value=1010), patch(
        "grobro.ha.sensor_cache.flush"
    ):
        result = merge_state(client, NEXA, {"battery3Soc": 0}, KNOWN_NEXA_REGISTERS,
                             detected_bat_count=2, max_bat=3, strict_logical_slots=True)
    assert "battery2Soc" not in result
    assert result["battery3Soc"] == 0
    assert client._persistent_sensor_cache[NEXA]["values"]["battery3Soc"]["value"] == 0


def test_nexa_ingress_inventory_uses_logical_values_and_does_not_invent_serials():
    from grobro.ha import device_inventory

    with patch.object(device_inventory, "_DEVICES", {}):
        device_inventory.observe_telemetry(NEXA, {
            "battery1Serial": NEXA, "battery1Soc": 42, "battery1Temp": 12.5,
            "battery3Serial": PACK_B, "battery3Soc": 0,
        }, 3)
        snapshot = device_inventory.get_device_inventory()[0]
        assert snapshot["family"] == "nexa"
        assert snapshot["batteries"] == [
            {"slot": 1, "serial": NEXA, "soc": 42, "temperature": 12.5},
            {"slot": 2},
            {"slot": 3, "serial": PACK_B, "soc": 0},
        ]


def test_nexa_ingress_state_contains_full_serials_and_manual_assignment(tmp_path, monkeypatch):
    from grobro.ha.battery_position import load_battery_ui_state, save_manual_assignments

    monkeypatch.chdir(tmp_path)
    client = SimpleNamespace()
    prepare_nexa_battery_payload(client, NEXA, {
        "batteryPackageQuantity": 3, "battery1Serial": NEXA,
        "battery2Serial": PACK_A, "battery3Serial": PACK_B,
    }, use_stable_auto=True)
    save_manual_assignments(NEXA, {"2": PACK_B, "3": PACK_A})
    entry = load_battery_ui_state()["devices"][0]
    assert entry["device_id"] == NEXA
    assert entry["detected"] == [
        {"physical_slot": 2, "serial": PACK_A},
        {"physical_slot": 3, "serial": PACK_B},
    ]
    assert entry["manual"]["2"] == PACK_B
    assert entry["automatic"]["3"] == PACK_B


def test_nexa_replacement_cannot_steal_a_reserved_logical_slot():
    old_a, old_b, old_c = PACK_A, PACK_B, "0PVP000PACKC003"
    replacement = "0PVP000PACKD004"
    client = SimpleNamespace(_battery_position_maps={
        NEXA: {old_a: 2, old_b: 3, old_c: 4},
    })
    frame = {"batteryPackageQuantity": 2, "battery1Serial": NEXA,
             "battery2Serial": replacement, "battery2Soc": 85}
    with patch("grobro.ha.battery_position._manual_positions", return_value={}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ):
        result, _, strict = prepare_nexa_battery_payload(client, NEXA, frame, use_stable_auto=True)
    assert strict
    assert "battery2Soc" not in result
    assert "battery3Soc" not in result
    assert "battery4Soc" not in result
    assert client._battery_position_maps[NEXA] == {old_a: 2, old_b: 3, old_c: 4}


def test_nexa_explicit_manual_replacement_is_allowed():
    replacement = "0PVP000PACKD004"
    client = SimpleNamespace(_battery_position_maps={
        NEXA: {PACK_A: 2, PACK_B: 3, "0PVP000PACKC003": 4},
    })
    frame = {"batteryPackageQuantity": 2, "battery1Serial": NEXA,
             "battery2Serial": replacement, "battery2Soc": 85}
    with patch("grobro.ha.battery_position._manual_positions", return_value={NEXA: {2: replacement}}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ):
        result, highest, strict = prepare_nexa_battery_payload(client, NEXA, frame, use_stable_auto=True)
    assert strict and highest == 2
    assert result["battery2Serial"] == replacement
    assert result["battery2Soc"] == 85


def test_nexa_duplicate_serials_are_not_mapped():
    client = SimpleNamespace(_battery_position_maps={})
    frame = {"batteryPackageQuantity": 3, "battery1Serial": NEXA,
             "battery2Serial": PACK_A, "battery2Soc": 17,
             "battery3Serial": PACK_A, "battery3Soc": 48}
    with patch("grobro.ha.battery_position._manual_positions", return_value={}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ) as record:
        result, _, strict = prepare_nexa_battery_payload(client, NEXA, frame, use_stable_auto=True)
    assert strict
    assert "battery2Soc" not in result and "battery3Soc" not in result
    assert client._battery_position_maps == {}
    record.assert_not_called()


def test_nexa_unreadable_assignment_storage_does_not_fall_back_to_physical_slots():
    client = SimpleNamespace()
    frame = {"batteryPackageQuantity": 2, "battery1Serial": NEXA,
             "battery2Serial": PACK_A, "battery2Soc": 17}
    with patch("grobro.ha.battery_position._manual_positions", return_value={}), patch(
        "grobro.ha.battery_position._record_detected_serials"
    ), patch("grobro.ha.battery_position._position_maps", side_effect=OSError("unreadable")):
        result, _, strict = prepare_nexa_battery_payload(client, NEXA, frame, use_stable_auto=True)
    assert strict
    assert "battery2Soc" not in result


def test_confirmed_nexa_logical_slot_survives_smaller_physical_count():
    from grobro.ha.client import _resolve_max_bat

    with patch("grobro.ha.client.MAX_BAT", "auto"), patch("grobro.ha.client._MAX_BAT_CACHE", {}):
        assert _resolve_max_bat(NEXA, {"batteryPackageQuantity": 2}, logical_max=4) == 4
        assert _resolve_max_bat(NEXA, {"batteryPackageQuantity": 1}) == 4
        assert _resolve_max_bat(NEXA) == 4
    with patch("grobro.ha.client.MAX_BAT", 2):
        assert _resolve_max_bat(NEXA, {"batteryPackageQuantity": 4}, logical_max=4) == 2
