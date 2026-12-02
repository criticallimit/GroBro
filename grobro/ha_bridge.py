"""
Home Assistant extension for Better GroBro.

The executable entrypoint owns only the small bootstrap concerns directly:
logging, environment configuration, callback wiring and client lifecycle.
Protocol, Home Assistant discovery, diagnostics, performance and persistence
logic remain in focused modules.
"""

import logging
import os

from grobro import grobro, ha, model
from grobro.broker.status import bind_clients
from grobro.broker.ha_broker import internal_enabled, internal_credentials, managed_ha_broker
from grobro.grobro.signals import SignalHandler
from grobro.ha.battery_ingress import start_battery_ingress_server
from grobro.ha.supervisor_config import mark_process_log_start

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"


def configure_logging():
    """Apply LOG_LEVEL deterministically, even if a handler already exists."""
    log_level = os.getenv("LOG_LEVEL", "ERROR").upper()
    level = getattr(logging, log_level, None)
    if not isinstance(level, int):
        log_level = "ERROR"
        level = logging.ERROR
        print("Invalid LOG_LEVEL; USING DEFAULT LOG Level(Error)")

    logging.basicConfig(level=level, format=_LOG_FORMAT, force=True)
    logging.getLogger().setLevel(level)
    return log_level, logging.getLogger("grobro.ha_bridge")


def load_bridge_mqtt_configs():
    """Return source, HA target and Growatt forward MQTT configurations."""
    source = model.MQTTConfig.from_env(
        prefix="SOURCE",
        defaults=model.MQTTConfig(host="localhost", port=1883),
    )
    if internal_enabled():
        username, password = internal_credentials()
        target = model.MQTTConfig(host="127.0.0.1", port=1883, username=username, password=password)
    else:
        target = model.MQTTConfig.from_env(prefix="TARGET", defaults=source)
    forward = model.MQTTConfig.from_env(
        prefix="FORWARD",
        defaults=model.MQTTConfig(host="mqtt.growatt.com", port=7006),
    )
    return source, target, forward


def wire_clients(ha_client, grobro_client) -> None:
    """Connect GroBro and Home Assistant callbacks bidirectionally."""
    grobro_client.on_input_register = ha_client.publish_input_register
    grobro_client.on_holding_register_input = ha_client.publish_holding_register_input
    grobro_client.on_config = ha_client.set_config
    grobro_client.on_derived_config = ha_client.set_derived_config
    grobro_client.on_config_read_response = ha_client.handle_config_read_response
    grobro_client.on_config_register_value = ha_client.publish_config_register_value
    grobro_client.on_smart_meter = ha_client.publish_smart_meter
    grobro_client.on_ready = ha_client.handle_source_ready

    ha_client.on_command = grobro_client.send_command
    ha_client.on_config_read = grobro_client.send_config_read_message
    ha_client.config_reads_ready = grobro_client.config_reads_ready
    ha_client.on_config_command = (
        lambda dev, reg, val: grobro_client.send_config_message(dev, reg, val)
    )


def run_clients(ha_client, grobro_client, signal_handler) -> None:
    """Start both clients, wait for shutdown, and always stop both cleanly."""
    try:
        ha_client.start()
        grobro_client.start()
        LOG.info("Better GroBro started successfully")
        signal_handler.wait()
    finally:
        try:
            ha_client.stop()
        finally:
            grobro_client.stop()


LOG_LEVEL, LOG = configure_logging()
GROBRO_MQTT_CONFIG, HA_MQTT_CONFIG, FORWARD_MQTT_CONFIG = load_bridge_mqtt_configs()


if __name__ == "__main__":
    mark_process_log_start()

    with managed_ha_broker():
        ha_client = ha.Client(HA_MQTT_CONFIG)
        grobro_client = grobro.Client(GROBRO_MQTT_CONFIG, FORWARD_MQTT_CONFIG)
        wire_clients(ha_client, grobro_client)
        grobro_client.set_external_publish(ha_client._client.publish)

        bind_clients(grobro_client, ha_client)
        ingress_server = start_battery_ingress_server()
        try:
            run_clients(ha_client, grobro_client, SignalHandler())
        finally:
            ingress_server.shutdown()
            ingress_server.server_close()

        LOG.info("Stopped both clients. Exiting...")
