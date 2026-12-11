import ssl
from unittest.mock import Mock

import pytest

from grobro.model.mqtt_config import MQTTConfig
from grobro.model.growatt_registers import KNOWN_NOAH_REGISTERS, KNOWN_NEXA_REGISTERS


def test_noah_charging_power_register():
    reg = KNOWN_NOAH_REGISTERS.input_registers["charging_discharging"].growatt
    assert reg.position.register_no == 11
    assert reg.position.size == 2
    assert reg.data.parse((30250).to_bytes(2, "big")) == 250
    assert reg.data.parse((30000).to_bytes(2, "big")) == 0
    assert reg.data.parse((29750).to_bytes(2, "big")) == -250


@pytest.mark.parametrize("registers", [KNOWN_NOAH_REGISTERS, KNOWN_NEXA_REGISTERS])
def test_interval_seconds(registers):
    assert registers.config_registers["data_interval"].homeassistant.unit_of_measurement == "s"


@pytest.mark.parametrize("prefix", ["SOURCE", "TARGET"])
def test_tls_verification(monkeypatch, prefix):
    monkeypatch.setenv(prefix + "_MQTT_TLS", "true")
    monkeypatch.setenv(prefix + "_MQTT_TLS_VERIFY", "true")
    monkeypatch.setenv(prefix + "_MQTT_CA_FILE", "/share/ca.pem")
    cfg = MQTTConfig.from_env(prefix, MQTTConfig(host="broker", port=8883))
    client = Mock()
    cfg.configure_tls(client)
    client.tls_set.assert_called_once_with(ca_certs="/share/ca.pem", cert_reqs=ssl.CERT_REQUIRED)
    client.tls_insecure_set.assert_called_once_with(False)


def test_tls_legacy():
    client = Mock()
    MQTTConfig(host="broker", port=8883, use_tls=True).configure_tls(client)
    client.tls_set.assert_called_once_with(cert_reqs=ssl.CERT_NONE)
    client.tls_insecure_set.assert_called_once_with(True)


def test_tls_reject_invalid(monkeypatch):
    monkeypatch.setenv("SOURCE_MQTT_TLS", "false")
    monkeypatch.setenv("SOURCE_MQTT_TLS_VERIFY", "true")
    with pytest.raises(ValueError):
        MQTTConfig.from_env("SOURCE", MQTTConfig(host="broker", port=1883))
