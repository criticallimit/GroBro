from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from grobro.certcheck import CertificateInfo, CertificateMonitor, evaluate, check


NOW = datetime(2026, 11, 29, tzinfo=UTC)


def cert(days, root=False):
    return CertificateInfo("test", "issuer", root, NOW + timedelta(days=days), "RSA")


@pytest.mark.parametrize("days,complete,root,expected", [
    (-1, True, True, "expired"),
    (7, True, True, "expires_soon"),
    (30, True, False, "root_missing"),
    (30, True, True, "ok"),
    (30, False, False, "ok"),
])
def test_certificate_status(days, complete, root, expected):
    result = evaluate([cert(days, root)], complete, NOW)
    assert result["status"] == expected
    assert result["root_included"] == (root if complete else None)
    assert result["key_type"] == "RSA"


def test_unreachable_broker():
    with patch("grobro.certcheck.fetch_chain", side_effect=OSError("private host")):
        assert check("localhost", 8883) == {"status": "unreachable"}


def test_monitor_start_stop_idempotent():
    monitor = CertificateMonitor("localhost", 8883)
    with patch("grobro.certcheck.Timer") as timer:
        monitor.start()
        monitor.start()
        timer.assert_called_once_with(5, monitor._run)
        timer.return_value.start.assert_called_once()
        monitor.stop()
        timer.return_value.cancel.assert_called_once()
        monitor._run()
        assert timer.call_count == 1
