"""Passive fault diagnostics must not invent meanings or repeat log messages."""
from types import SimpleNamespace
from unittest.mock import patch

from grobro.ha.fault_diagnostics import describe_fault, observe_fault_codes


def test_spf_verified_codes_and_warning_bits():
    assert describe_fault("spf", "Fault_code", 2) == "Over temperature"
    assert describe_fault("spf", "Fault_code", 65535) == "Unknown fault code 65535"
    assert describe_fault("spf", "Warning_code", 3) == "Fan lock; Battery overcharged"
    assert describe_fault("spf", "Fault_value", 4) == "Unknown bit 2"


def test_neo_fault_is_not_interpreted_as_other_family():
    assert describe_fault("neo", "Fault_code", 2) == "Raw code 2"


def test_fault_log_only_changes_and_explicit_clear():
    client = SimpleNamespace()
    serial = "QMN000ABC1D2E3FG"
    with patch("grobro.ha.fault_diagnostics.LOG") as log:
        for payload in (
            {"Fault_code": 0},
            {"Fault_code": 5},
            {"Fault_code": 5},
            {},
            {"Fault_code": 1.5},
            {"Fault_code": float("nan")},
            {"Fault_code": 0},
            {"Fault_code": 0},
        ):
            observe_fault_codes(client, serial, payload)
        assert log.warning.call_count == 1
        assert log.info.call_count == 1


def test_gateway_and_unmapped_fields_are_ignored():
    client = SimpleNamespace()
    with patch("grobro.ha.fault_diagnostics.LOG") as log:
        observe_fault_codes(client, "RAQTEST", {"Fault_code": 5})
        observe_fault_codes(client, "QMNTEST", {"internalFaults": 2})
        log.warning.assert_not_called()
        log.info.assert_not_called()
