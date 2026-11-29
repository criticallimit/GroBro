from unittest.mock import patch

from grobro.ha.battery_ingress import start_battery_ingress_server
from grobro.health import check, main


def test_local_health_endpoint():
    server = start_battery_ingress_server(port=0)
    try:
        assert check(server.server_address[1]) is True
    finally:
        server.shutdown()
        server.server_close()


def test_health_unreachable_service():
    with patch("grobro.health.http.client.HTTPConnection") as connection:
        connection.return_value.request.side_effect = OSError("unavailable")
        assert check(8099) is False
        connection.return_value.close.assert_called_once()


def test_health_invalid_port(monkeypatch):
    monkeypatch.setenv("INGRESS_PORT", "invalid")
    assert check() is False


def test_health_exit_codes():
    with patch("grobro.health.check", return_value=True):
        assert main() == 0
    with patch("grobro.health.check", return_value=False):
        assert main() == 1
