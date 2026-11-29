import json

from grobro.ha.support_bundle import build_support_bundle


def test_support_bundle_does_not_export_identifying_values():
    inventory = [{
        "device_id": "0PVPSECRET123",
        "family": "noah",
        "connection_status": "online",
        "charging_discharging": 125,
        "out_power": "PRIVATE-HOST",
        "password": "SECRET-PASSWORD",
        "batteries": [{"slot": 1, "serial": "SECRET-BATTERY", "soc": 56, "temperature": 22}],
    }]
    bundle = build_support_bundle(inventory, {"enabled": True, "status": "connected", "host": "PRIVATE-HOST"})
    serialized = json.dumps(bundle)
    assert "SECRET" not in serialized
    assert "PRIVATE-HOST" not in serialized
    assert bundle["devices"][0]["device"] == "noah-1"
    assert bundle["devices"][0]["measurements"] == {"charging_discharging": 125}
    assert bundle["devices"][0]["batteries"] == [{"slot": 1, "soc": 56, "temperature": 22}]


def test_support_bundle_rejects_nonfinite_values_and_unknown_labels():
    bundle = build_support_bundle(
        [{"family": "secret", "connection_status": "private", "out_power": float("nan")}],
        {"enabled": "private", "status": "private"},
    )
    assert bundle["devices"][0]["family"] == "unknown"
    assert bundle["devices"][0]["connection_status"] == "unknown"
    assert bundle["devices"][0]["measurements"] == {}
    assert bundle["cloud"] == {"enabled": False, "status": "unknown"}
    json.dumps(bundle, allow_nan=False)
