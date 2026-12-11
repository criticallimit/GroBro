import logging
from typing import Optional
import os
import ssl
from pydantic import BaseModel

LOG = logging.getLogger(__name__)


def subscription_rejected(reason_codes) -> bool:
    """Recognize MQTT 3 failure codes and Paho MQTT 5 ReasonCode objects."""
    return any(
        getattr(reason, "is_failure", False) is True
        or (isinstance(reason, int) and reason >= 128)
        for reason in reason_codes
    )


def publish_succeeded(result) -> bool:
    """Whether Paho accepted a publish locally (not a delivery guarantee)."""
    status = getattr(result, "rc", None)
    if status is None and isinstance(result, (list, tuple)) and result:
        status = result[0]
    # Legacy callbacks return None; real Paho error codes are integers.
    return not isinstance(status, int) or status == 0

class MQTTConfig(BaseModel):
    host: str
    port: int
    use_tls: bool = False
    tls_verify: bool = False
    tls_ca_file: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None

    def configure_tls(self, client):
        if self.tls_verify and not self.use_tls:
            raise ValueError("MQTT TLS verification requires TLS")
        if self.tls_ca_file and not self.tls_verify:
            raise ValueError("MQTT CA file requires TLS verification")
        if self.use_tls:
            if self.tls_verify:
                client.tls_set(ca_certs=self.tls_ca_file, cert_reqs=ssl.CERT_REQUIRED)
                client.tls_insecure_set(False)
            else:
                client.tls_set(cert_reqs=ssl.CERT_NONE)
                client.tls_insecure_set(True)

    @staticmethod
    def from_env(prefix: str, defaults: "MQTTConfig") -> "MQTTConfig":
        host = os.getenv(f"{prefix}_MQTT_HOST", defaults.host)
        port = int(os.getenv(f"{prefix}_MQTT_PORT", defaults.port))
        use_tls = os.getenv(f"{prefix}_MQTT_TLS", str(defaults.use_tls)).lower() == "true"
        verify_raw = os.getenv(f"{prefix}_MQTT_TLS_VERIFY", "false").strip().lower()
        if verify_raw not in ("true", "false"):
            raise ValueError(f"{prefix}_MQTT_TLS_VERIFY must be true or false")
        tls_verify = verify_raw == "true"
        tls_ca_file = os.getenv(f"{prefix}_MQTT_CA_FILE") or None
        if tls_verify and not use_tls:
            raise ValueError(f"{prefix}_MQTT_TLS_VERIFY requires TLS")
        if tls_ca_file and not tls_verify:
            raise ValueError(f"{prefix}_MQTT_CA_FILE requires TLS verification")
        username = os.getenv(f"{prefix}_MQTT_USER", defaults.username)
        password = os.getenv(f"{prefix}_MQTT_PASS", defaults.password)

        LOG.info(f"Loading MQTT configuration from environment (prefix: {prefix})")
        LOG.info(f"MQTT Host: {username if username else 'anonymous'}{':***' if password else ''}@{host}:{port} (TLS: {use_tls})")

        return MQTTConfig(
            host=host,
            port=port,
            use_tls=use_tls,
            tls_verify=tls_verify,
            tls_ca_file=tls_ca_file,
            username=username,
            password=password,
        )
