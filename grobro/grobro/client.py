"""
Client for the grobro mqtt side, handling messages from/to
* growatt cloud
* growatt devices
"""

import logging
import os
import re
import ssl
import struct
import threading
import time
from collections import deque
from functools import lru_cache
from typing import Callable
from pathlib import Path

import paho.mqtt.client as mqtt
from paho.mqtt.client import MQTTMessage

from grobro import model
from grobro.grobro import parser
from grobro.grobro.builder import (
    append_crc,
    build_config_read_packet,
    build_config_write_packet,
    scramble,
)
from grobro.grobro.cloud_policy import CloudForwardingPolicy
from grobro.grobro import cloud_status
from grobro.grobro.diagnostic_io import DiagnosticWriter, diagnostic_scope
from grobro.grobro.raw_dump import dump_message_jsonl
from grobro.grobro.register_debug import (
    REGISTER_DEBUG as REGISTER_CAPTURE_ENABLED,
    capture_modbus_message,
    capture_noah_0103,
)
from grobro.grobro.noah_traffic_debug import (
    REGISTER_DEBUG as NOAH_TRAFFIC_CAPTURE_ENABLED,
    capture_noah_mqtt_traffic,
)
from grobro.model.growatt_registers import (
    HomeAssistantHoldingRegisterInput,
    HomeAssistantHoldingRegisterValue,
    HomeAssistantInputRegister,
)
from grobro.model.modbus_function import GrowattModbusFunctionSingle
from grobro.model.modbus_message import GrowattModbusFunction, GrowattModbusMessage
from grobro.model.mqtt_config import MQTTConfig, publish_succeeded, subscription_rejected


_DEVICE_ID_RE = re.compile(r"[^A-Za-z0-9]")


@lru_cache(maxsize=256)
def _extract_device_id(topic: str) -> str:
    """Extract and cache the device serial from the last MQTT topic segment.

    Growatt device serials are alphanumeric (A-Z, 0-9). Some dongles
    (e.g. ShineWiFi-X2 / XH family) include stray trailing bytes in the
    SUBSCRIBE topic, such as `s/33/ZGQ0F5601J?\\x18`. Strip everything
    that isn't a valid serial character.
    """
    return _DEVICE_ID_RE.sub("", str(topic).rsplit("/", 1)[-1])


def _normalize_neo_output_power_limit(value):
    """NEO reports raw 1 for a fully open (100%) output limit."""
    return 100 if value == 1 else value


def _known_registers_for_device(device_id: str):
    """Compatibility wrapper around the central device-family registry."""
    return model.get_known_registers(device_id)


def _device_label(device_id: str) -> str:
    """Human-readable device label for user-facing logs."""
    return f"{model.get_device_type_name(device_id)} {device_id}"


def _config_register_name(device_id: str, register_no: int) -> str | None:
    """Return the configured human-readable name for a config register."""
    known_registers = _known_registers_for_device(device_id)
    if known_registers:
        for name, reg in known_registers.config_registers.items():
            if reg.growatt.register_no == register_no:
                return getattr(getattr(reg, "homeassistant", None), "name", None) or name
    return None


def _config_register_key(device_id: str, register_no: int) -> str | None:
    """Return the internal config key, not the translated HA display name."""
    known_registers = _known_registers_for_device(device_id)
    if known_registers:
        for name, reg in known_registers.config_registers.items():
            if reg.growatt.register_no == register_no:
                return name
    return None


def _config_register_label(device_id: str, register_no: int) -> str:
    """Return a stable user-facing config register label."""
    display_name = _config_register_name(device_id, register_no)
    if display_name:
        return f'"{display_name}" (register {register_no})'
    return f'"Unknown setting" (register {register_no})'


def _publish_checked(client, topic: str, payload=None, **kwargs):
    """Publish and warn when Paho rejects the request locally."""
    if (
        NOAH_TRAFFIC_CAPTURE_ENABLED
        and payload is not None
        and "/33/" in str(topic)
    ):
        device_id = _extract_device_id(topic)
        if model.uses_noah_protocol(device_id):
            properties = kwargs.get("properties")
            if properties is MQTT_PROP_FORWARD_GROWATT:
                direction = "grobro_to_device_from_cloud"
            elif properties is MQTT_PROP_FORWARD_HA:
                direction = "grobro_to_device_from_ha"
            else:
                direction = "grobro_to_cloud_or_device"
            try:
                decoded = parser.unscramble(payload)
            except Exception:
                decoded = None
            capture_noah_mqtt_traffic(
                device_id=device_id,
                direction=direction,
                topic=topic,
                payload=payload,
                decoded=decoded,
                qos=kwargs.get("qos"),
                retain=kwargs.get("retain"),
                forwarded_for=None,
            )

    result = client.publish(topic, payload, **kwargs)
    status = getattr(result, "rc", None)
    if status is None:
        try:
            status = result[0]
        except (TypeError, IndexError, KeyError):
            status = None
    if status not in (None, 0):
        LOG.warning("Could not send an MQTT message to %s (error code %s)", topic, status)
    return result


LOG = logging.getLogger(__name__)
HA_BASE_TOPIC = os.getenv("HA_BASE_TOPIC", "homeassistant")

# Preserve the established module-level settings for compatibility while
# delegating all forwarding decisions to one focused policy object.
GROWATT_CLOUD = os.getenv("GROWATT_CLOUD", "false").strip()
GROWATT_CLOUD_CONFIG_FILTER = os.getenv("GROWATT_CLOUD_CONFIG_FILTER", "false").lower()
_CLOUD_POLICY = CloudForwardingPolicy.parse(
    GROWATT_CLOUD,
    GROWATT_CLOUD_CONFIG_FILTER,
)
GROWATT_CLOUD_ENABLED = _CLOUD_POLICY.enabled
GROWATT_CLOUD_FILTER = set(_CLOUD_POLICY.allowlist)
# Kept as a compatibility alias for older tests/extensions that patched this
# internal value. Runtime decisions still go through CloudForwardingPolicy.
_cloud_lower = GROWATT_CLOUD.lower()


def _current_cloud_policy() -> CloudForwardingPolicy:
    """Resolve cloud policy from compatibility module variables.

    The public/legacy module variables remain patchable for tests and external
    integrations, while all actual allow/block decisions are centralized in
    CloudForwardingPolicy.
    """
    if not GROWATT_CLOUD_ENABLED:
        cloud_value = "false"
    elif _cloud_lower == "true":
        cloud_value = "true"
    elif GROWATT_CLOUD_FILTER:
        cloud_value = ",".join(sorted(GROWATT_CLOUD_FILTER))
    else:
        cloud_value = GROWATT_CLOUD or "true"
    return _cached_cloud_policy(cloud_value, GROWATT_CLOUD_CONFIG_FILTER)


CLOUD_SHUTDOWN_TIMEOUT = 3.0
MAX_PENDING_CONFIG_WRITES = 128

@lru_cache(maxsize=16)
def _cached_cloud_policy(cloud_value, config_filter):
    return CloudForwardingPolicy.parse(cloud_value, config_filter)


DUMP_MESSAGES = os.getenv("DUMP_MESSAGES", "false").lower() == "true"
DUMP_DIR = os.getenv("DUMP_DIR", "/dump")

# Property to flag messages forwarded from growatt cloud
MQTT_PROP_FORWARD_GROWATT = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
MQTT_PROP_FORWARD_GROWATT.UserProperty = [("forwarded-for", "growatt")]

# Property to flag messages as forwarded from ha
MQTT_PROP_FORWARD_HA = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
MQTT_PROP_FORWARD_HA.UserProperty = [("forwarded-for", "ha")]


class _PendingRegister(int):
    """Identity-bearing int for safe rollback if another callback consumes an ACK."""


class Client:
    on_config: Callable[[str, model.DeviceConfig], None]
    on_input_register: Callable[HomeAssistantInputRegister, None]
    on_holding_register_input: Callable[HomeAssistantHoldingRegisterInput, None]
    on_derived_config = None
    on_config_read_response = None
    on_config_register_value = None
    on_smart_meter = None
    on_ready = None

    _client: mqtt.Client
    _forward_mqtt_config: model.MQTTConfig

    def __init__(self, grobro_mqtt: MQTTConfig, forward_mqtt: MQTTConfig):
        broker_mode = os.getenv("DEVICE_BROKER", "external").strip().lower()
        self._async_cloud = broker_mode == "builtin"
        if broker_mode == "builtin":
            from grobro.broker.transport import BuiltinTransport
            self._client = BuiltinTransport()
        elif broker_mode == "external":
            LOG.info(
                "Starting Better GroBro MQTT connection to %s:%s",
                grobro_mqtt.host,
                grobro_mqtt.port,
            )
            client_id_suffix = os.getenv("MQTT_CLIENT_SUFFIX", "")
            client_id = f"grobro-grobro{('-' + client_id_suffix) if client_id_suffix else ''}"

            self._client = mqtt.Client(
                client_id=client_id,
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                protocol=mqtt.MQTTv5,
            )

            if grobro_mqtt.username:
                self._client.username_pw_set(grobro_mqtt.username, grobro_mqtt.password)
            grobro_mqtt.configure_tls(self._client)
            self._client.connect_async(grobro_mqtt.host, grobro_mqtt.port, 60)
        else:
            raise ValueError("DEVICE_BROKER must be external or builtin")
        self._client.on_message = self.__on_message
        self._client.on_connect = self.__on_connect
        self._client.on_connect_fail = self.__on_connect_fail
        self._client.on_subscribe = self.__on_subscribe
        self._client.on_disconnect = self.__on_disconnect
        self._config_read_ready = threading.Event()
        self._forward_mqtt_config = forward_mqtt
        self._forward_clients: dict[str, mqtt.Client] = {}
        self._forward_lifecycle_lock = threading.RLock()
        self._forward_stopped = False
        cloud_status.clear()
        self._diagnostic_writer = DiagnosticWriter()
        self._ptq_for_raq: dict[str, str] = {}
        self._gateway_dirty = set()
        # Dedicated links survive partial gateway config packets and restart.
        # Also restore links from established config files for older data.
        for pattern in ("config_*.json", "gateway_*.json"):
            for path in Path(".").glob(pattern):
                gateway_id = path.stem.split("_", 1)[1]
                if model.is_gateway(gateway_id):
                    config = model.DeviceConfig.from_file(str(path))
                    self._remember_gateway(gateway_id, config.serial_number if config else None, persist=False)
        self._smart_meter_state_cache: dict[str, str] = {}
        self._pending_config_writes: dict[str, deque[int]] = {}
        self._config_ack_tracking_disabled: set[str] = set()
        self._pending_config_lock = threading.Lock()
        self._config_write_readback_timers: dict[tuple[str, int], threading.Timer] = {}

    def set_external_publish(self, publish):
        """Route non-device publications through the HA broker in builtin mode."""
        from grobro.broker.transport import BuiltinTransport
        if isinstance(self._client, BuiltinTransport):
            self._client.external_publish = publish

    def start(self):
        LOG.debug("GroBro: Start")
        result = self._client.loop_start()
        if isinstance(result, int) and result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Could not start MQTT network loop (error code {result})")

    def stop(self):
        LOG.debug("GroBro: Stop")
        self._config_read_ready.clear()
        with self._forward_lifecycle_lock:
            if self._forward_stopped:
                return
            self._forward_stopped = True
            forwards = list(self._forward_clients.values())

        def stop_client(client):
            try:
                client.disconnect()
            except Exception:
                LOG.exception("Could not disconnect an MQTT client during shutdown")
            finally:
                try:
                    client.loop_stop()
                except Exception:
                    LOG.exception("Could not stop an MQTT loop during shutdown")

        workers = []
        try:
            # A DNS/TLS call in a Paho cloud thread must not hold shutdown forever.
            for client in forwards:
                try:
                    worker = threading.Thread(target=stop_client, args=(client,), name="grobro-cloud-stop", daemon=True)
                    worker.start()
                except (RuntimeError, OSError):
                    # disconnect() also terminates Paho's network loop. Do not
                    # synchronously join a potentially stalled DNS/TLS thread.
                    LOG.exception("Could not start cloud shutdown worker; disconnecting without join")
                    try:
                        client.disconnect()
                    except Exception:
                        LOG.exception("Could not disconnect a cloud client during shutdown")
                    continue
                workers.append(worker)
            stop_client(self._client)
            deadline = time.monotonic() + CLOUD_SHUTDOWN_TIMEOUT
            for worker in workers:
                worker.join(max(0, deadline - time.monotonic()))
            if any(worker.is_alive() for worker in workers):
                LOG.warning("Cloud network shutdown is delayed; continuing shutdown")
        finally:
            with self._forward_lifecycle_lock:
                self._forward_clients.clear()
            cloud_status.clear()
            with self._pending_config_lock:
                for timer in self._config_write_readback_timers.values():
                    timer.cancel()
                self._config_write_readback_timers.clear()
                self._pending_config_writes.clear()
                self._config_ack_tracking_disabled.clear()
            self._diagnostic_writer.stop()

    @diagnostic_scope
    def send_command(self, cmd: GrowattModbusFunctionSingle):
        if model.is_gateway(cmd.device_id):
            endpoint = self._ptq_for_raq.get(cmd.device_id)
            if not endpoint:
                LOG.warning("Inverter identity behind %s is not known yet", cmd.device_id)
                return (mqtt.MQTT_ERR_NO_CONN, None)
            cmd = cmd.model_copy(update={"device_id": endpoint})
        scrambled = scramble(cmd.build_grobro())
        final_payload = append_crc(scrambled)

        topic = f"s/33/{cmd.device_id}"
        LOG.debug("Send command: %s: %s: %s", type(cmd).__name__, topic, cmd)

        return _publish_checked(
            self._client,
            topic,
            final_payload,
            properties=MQTT_PROP_FORWARD_HA,
        )

    def _remember_gateway(self, gateway_id: str, endpoint: str | None, *, persist=True):
        if not model.is_gateway(gateway_id) or not endpoint or not str(endpoint).startswith("PTQ"):
            return
        changed = self._ptq_for_raq.get(gateway_id) != endpoint
        if not changed and gateway_id not in self._gateway_dirty:
            return
        self._ptq_for_raq[gateway_id] = endpoint
        if persist:
            already_dirty = gateway_id in self._gateway_dirty
            self._gateway_dirty.add(gateway_id)
            try:
                model.DeviceConfig(serial_number=endpoint).to_file(f"gateway_{gateway_id}.json")
            except OSError:
                if not already_dirty:
                    LOG.exception("Could not persist gateway identity for %s; will retry", gateway_id)
            else:
                self._gateway_dirty.discard(gateway_id)

    @diagnostic_scope
    def send_config_read_message(self, device_id: str, register_no: int):
        final_payload = build_config_read_packet(device_id, register_no)
        topic = f"s/33/{device_id}"

        LOG.info(
            "Better GroBro -> %s: request config %s",
            _device_label(device_id),
            _config_register_label(device_id, register_no),
        )
        return _publish_checked(
            self._client,
            topic,
            final_payload,
            properties=MQTT_PROP_FORWARD_HA,
        )

    @diagnostic_scope
    def send_config_message(self, device_id: str, register_no: int, value: str):
        final_payload = build_config_write_packet(device_id, register_no, value)
        topic = f"s/33/{device_id}"

        # Never log the value: config registers can contain credentials.
        LOG.info(
            "Better GroBro -> %s: write config %s",
            _device_label(device_id),
            _config_register_label(device_id, register_no),
        )
        reservation = _PendingRegister(register_no)
        with self._pending_config_lock:
            if self._forward_stopped:
                return (mqtt.MQTT_ERR_NO_CONN, None)
            if device_id not in self._config_ack_tracking_disabled:
                pending = self._pending_config_writes.setdefault(device_id, deque())
                if len(pending) >= MAX_PENDING_CONFIG_WRITES:
                    # Tracking is only for log labels. Dropping the oldest item
                    # would wrongly match a delayed, ambiguous ACK to a newer
                    # write. Keep sending commands, but stop guessing until the
                    # process restarts; ACKs with explicit registers still log.
                    self._pending_config_writes.pop(device_id, None)
                    self._config_ack_tracking_disabled.add(device_id)
                    LOG.warning("Config ACK tracking limit reached for %s; ambiguous ACKs will use their reported register", device_id)
                else:
                    pending.append(reservation)
        accepted = False
        try:
            result = _publish_checked(
                self._client, topic, final_payload, properties=MQTT_PROP_FORWARD_HA,
            )
            status = getattr(result, "rc", None)
            if status is None:
                try:
                    status = result[0]
                except (TypeError, IndexError, KeyError):
                    status = None
            accepted = status in (None, 0)
            if accepted and _config_register_key(device_id, register_no) in {
                "data_interval", "time_zone",
            }:
                # A subset of devices does not send a usable config-write ACK.
                # Read the actual setting shortly after local MQTT acceptance,
                # independently of the ACK. Never mirror the requested value.
                self._schedule_config_write_readback(device_id, register_no)
            return result
        finally:
            if not accepted:
                with self._pending_config_lock:
                    pending = self._pending_config_writes.get(device_id)
                    if pending is not None:
                        for index, item in enumerate(pending):
                            if item is reservation:
                                del pending[index]
                                break
                        if not pending:
                            self._pending_config_writes.pop(device_id, None)

    def _schedule_config_write_readback(self, device_id: str, register_no: int) -> None:
        key = (device_id, register_no)

        def readback():
            with self._pending_config_lock:
                if self._forward_stopped or self._config_write_readback_timers.get(key) is not timer:
                    return
                self._config_write_readback_timers.pop(key, None)
            try:
                result = self.send_config_read_message(device_id, register_no)
                if not publish_succeeded(result):
                    LOG.warning("MQTT rejected config readback for %s R%s", _device_label(device_id), register_no)
            except (OSError, RuntimeError, ValueError):
                LOG.exception("Could not read back %s R%s after config write", _device_label(device_id), register_no)

        timer = threading.Timer(1.0, readback)
        timer.daemon = True
        with self._pending_config_lock:
            if self._forward_stopped:
                return
            previous = self._config_write_readback_timers.get(key)
            if previous is not None:
                previous.cancel()
            self._config_write_readback_timers[key] = timer
            timer.start()

    @staticmethod
    def _validated_config_measurement(device_id: str, register_no: int, value):
        """Validate shared R4/R76 HA values without guessing unit conversions.

        R4 is configured in minutes in HA; do not treat larger numbers as
        seconds or project them into the number entity. RSSI uses signed dBm.
        Other registers keep their existing protocol handling.
        """
        limits = {4: (0, 60), 76: (-120, -1)}
        if register_no not in limits:
            return value
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            LOG.debug("Ignoring non-numeric config state for %s R%s",
                      _device_label(device_id), register_no)
            return None
        low, high = limits[register_no]
        if not low <= number <= high:
            LOG.debug("Ignoring out-of-range config state for %s R%s",
                      _device_label(device_id), register_no)
            return None
        return number

    def _publish_config_state(self, device_id: str, register_no: int, value, *, retain: bool, source: str | None = None) -> None:
        """Publish one validated config value by the same HA path for any wire format."""
        checked = self._validated_config_measurement(device_id, register_no, value)
        if checked is None:
            return
        value = checked
        if callable(self.on_config_register_value):
            result = self.on_config_register_value(device_id, register_no, value, retain=retain)
        else:
            topic = f"{HA_BASE_TOPIC}/config/grobro/{device_id}/{register_no}/get"
            result = _publish_checked(self._client, topic, value, retain=retain)
        if not publish_succeeded(result):
            LOG.warning("MQTT rejected Home Assistant config state for %s R%s",
                        _device_label(device_id), register_no)
        elif register_no == 76 and source:
            # A runtime guard may return None during shutdown; only an explicit
            # Paho success code proves local MQTT acceptance. A successful
            # publish still does not prove delivery/processing by HA.
            status = getattr(result, "rc", None)
            if status is None and isinstance(result, (tuple, list)) and result:
                status = result[0]
            if status == 0:
                LOG.info("%s -> Better GroBro: Wi-Fi signal %s dBm received via %s; HA MQTT publish accepted",
                         _device_label(device_id), value, source)
            else:
                LOG.info("%s -> Better GroBro: Wi-Fi signal %s dBm received via %s; HA MQTT publish not confirmed",
                         _device_label(device_id), value, source)

    def _sanitize_tlv_config_measurements(self, device_id: str, config: model.DeviceConfig) -> model.DeviceConfig:
        """Do not merge invalid TLV measurements into cached device metadata.

        Preserve all other configuration fields and allow partial packets to
        leave previously received valid measurements untouched.
        """
        corrections = {}
        for register_no, field in ((4, "data_interval"), (76, "wifi_signal")):
            raw = getattr(config, field, None)
            if raw is None:
                continue
            validated = self._validated_config_measurement(device_id, register_no, raw)
            if validated is None:
                corrections[field] = None
        return config.model_copy(update=corrections) if corrections else config

    def _publish_tlv_config_states(self, device_id: str, config: model.DeviceConfig) -> None:
        """Mirror safe, exposed TLV telemetry; do not acknowledge pending reads.

        Full configuration packets are asynchronous snapshots and are not necessarily
        replies to the currently outstanding config-register request.
        """
        known = _known_registers_for_device(device_id)
        if known is None:
            return
        for name, attribute in (
            ("data_interval", "data_interval"),
            ("wifi_signal_strength", "wifi_signal"),
        ):
            definition = known.config_registers.get(name)
            if definition is None or not definition.homeassistant.publish:
                continue
            raw = getattr(config, attribute, None)
            if raw is None:
                continue
            value = self._validated_config_measurement(
                device_id, definition.growatt.register_no, raw,
            )
            if value is None:
                continue
            try:
                self._publish_config_state(device_id, definition.growatt.register_no, value, retain=True, source="device configuration telegram")
            except Exception as exc:
                LOG.warning("Could not publish TLV config state for %s R%s (%s)",
                            _device_label(device_id), definition.growatt.register_no, type(exc).__name__)

    def config_reads_ready(self) -> bool:
        """Reads need both a connection and the subscription for their replies."""
        return self._config_read_ready.is_set() and self._client.is_connected()

    def __on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        self._config_read_ready.clear()

    def __on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if self._forward_stopped:
            return
        if subscription_rejected(reason_codes):
            self._config_read_ready.clear()
            if not getattr(self, "_subscription_failure_logged", False):
                LOG.error("Growatt MQTT broker rejected a subscription; check broker permissions")
            self._subscription_failure_logged = True
        else:
            self._subscription_failure_logged = False
            self._config_read_ready.set()
            if self.on_ready:
                self.on_ready()

    def __on_connect_fail(self, client, userdata):
        if self._forward_stopped or getattr(self, "_connection_failure_logged", False):
            return
        self._connection_failure_logged = True
        LOG.error("Growatt MQTT connection failed; automatic reconnection remains active")

    def __on_connect(self, client, userdata, flags, reason_code, properties):
        self._config_read_ready.clear()
        if self._forward_stopped:
            return
        if getattr(reason_code, "is_failure", False):
            self.__on_connect_fail(client, userdata)
            return
        self._connection_failure_logged = False
        LOG.debug("Connected to GroBro MQTT server with result code %s", reason_code)
        self._smart_meter_state_cache.clear()
        # Local rejection means no SUBACK will arrive; keep config reads
        # disabled and report the problem instead of silently waiting.
        try:
            subscribe_result = client.subscribe("c/#")
        except (OSError, RuntimeError, ValueError) as exc:
            LOG.error("Could not subscribe to Growatt MQTT c/# (%s); retry on reconnect", type(exc).__name__)
            return
        if not publish_succeeded(subscribe_result):
            LOG.error("Growatt MQTT rejected c/# subscription locally; retry on reconnect")

    @diagnostic_scope
    def __on_message(self, client, userdata, msg: MQTTMessage):
        if getattr(self, "_forward_stopped", False):
            return
        # check for forwarded messages and ignore them
        forwarded_for = get_property(msg, "forwarded-for")
        if forwarded_for in {"ha", "growatt"}:
            if NOAH_TRAFFIC_CAPTURE_ENABLED:
                debug_device_id = _extract_device_id(msg.topic)
                if model.uses_noah_protocol(debug_device_id):
                    try:
                        decoded = parser.unscramble(msg.payload)
                    except Exception:
                        decoded = None
                    capture_noah_mqtt_traffic(
                        device_id=debug_device_id,
                        direction="device_to_grobro",
                        topic=msg.topic,
                        payload=msg.payload,
                        decoded=decoded,
                        qos=getattr(msg, "qos", None),
                        retain=getattr(msg, "retain", None),
                        forwarded_for=forwarded_for,
                    )
            LOG.debug("Message forwarded from %s. Skipping...", forwarded_for)
            return

        if LOG.isEnabledFor(logging.DEBUG):
            file_name = get_property(msg, "file")
            LOG.debug("Received message (%s): %s: %s", file_name, msg.topic, msg.payload)
        if DUMP_MESSAGES:
            dump_message_binary(msg.topic, msg.payload)
        try:
            device_id = _extract_device_id(msg.topic)
            if not device_id:
                LOG.debug("Ignoring MQTT message without a usable device id: %s", msg.topic)
                return

            cloud_policy = _current_cloud_policy()
            if cloud_policy.allows_device(device_id):
                try:
                    self.__publish_to_growatt_server(
                        device_id,
                        msg.topic,
                        msg.payload,
                        msg.qos,
                        msg.retain,
                    )
                except Exception as exc:
                    LOG.error("Could not forward device data to Growatt Cloud (%s)", exc)

            unscrambled = parser.unscramble(msg.payload)
            if NOAH_TRAFFIC_CAPTURE_ENABLED and model.uses_noah_protocol(device_id):
                capture_noah_mqtt_traffic(
                    device_id=device_id,
                    direction="device_to_grobro",
                    topic=msg.topic,
                    payload=msg.payload,
                    decoded=unscrambled,
                    qos=getattr(msg, "qos", None),
                    retain=getattr(msg, "retain", None),
                    forwarded_for=forwarded_for,
                )
            if len(unscrambled) < 8:
                LOG.debug("Ignoring truncated Growatt message for %s", device_id)
                return
            if LOG.isEnabledFor(logging.DEBUG):
                LOG.debug("Received: %s %s", msg.topic, unscrambled.hex(" "))

            # Read msg_type from both possible offsets
            msg_type_4 = struct.unpack_from(">H", unscrambled, 4)[0]
            msg_type = struct.unpack_from(">H", unscrambled, 6)[0]

            # Config TLV: NEO=340,341 / NOAH=387 at offset 4; ShineWeLink=0x0129 at offset 6
            if msg_type_4 in (340, 341, 387) or msg_type == 0x0129:
                config_offset = parser.find_config_offset(unscrambled)
                config = parser.parse_config_type(unscrambled, config_offset)
                config = self._sanitize_tlv_config_measurements(device_id, config)
                if config and (
                    msg_type_4 in (340, 341, 387)
                    or msg_type == 0x0129
                    or config.serial_number
                ):
                    self.on_config(device_id, config)
                    self._publish_tlv_config_states(device_id, config)
                    self._remember_gateway(device_id, config.serial_number)
                    LOG.info(
                        "%s -> Better GroBro: device settings received",
                        _device_label(device_id),
                    )
                    # Extract PTQ inverter serial from ShineWeLink dongle config
                    if msg_type == 0x0129 and len(unscrambled) >= 68:
                        ptq_serial = (
                            unscrambled[38:68]
                            .rstrip(b"\x00")
                            .decode("ascii", errors="replace")
                            .strip()
                        )
                        if ptq_serial.startswith("PTQ"):
                            self._remember_gateway(device_id, ptq_serial)
                            ptq_config = model.DeviceConfig(serial_number=ptq_serial)
                            ptq_config.device_type = "55"
                            if getattr(config, "model_id", None):
                                ptq_config.model_id = config.model_id
                            if getattr(config, "sw_version", None):
                                ptq_config.sw_version = config.sw_version
                            if getattr(config, "wifi_signal", None) is not None:
                                ptq_config.wifi_signal = config.wifi_signal
                            callback = self.on_derived_config or self.on_config
                            callback(ptq_serial, ptq_config)
                            LOG.info(
                                "Detected NEO inverter %s behind ShineWeLink %s",
                                ptq_serial,
                                device_id,
                            )
                return

            # Config READ response (281). NEO can bundle multiple config
            # register TLVs in one response (observed: R76 Wi-Fi RSSI + R5).
            if msg_type == 281:
                cfg = parser.parse_config_message(unscrambled)
                entries = cfg.get("entries") or [
                    {
                        "register_no": cfg["register_no"],
                        "value": cfg["value"],
                    }
                ]
                is_compound = len(entries) > 1

                if is_compound:
                    LOG.debug(
                        "Received compound config response for %s: %s",
                        cfg["device_id"],
                        ", ".join(
                            f"reg={entry['register_no']}"
                            for entry in entries
                        ),
                    )
                else:
                    LOG.info(
                        "%s -> Better GroBro: received %s",
                        _device_label(cfg["device_id"]),
                        _config_register_label(
                            cfg["device_id"],
                            cfg["register_no"],
                        ),
                    )

                known_registers = _known_registers_for_device(cfg["device_id"])
                for entry in entries:
                    register_no = entry["register_no"]
                    value = entry["value"]

                    config_name = None
                    register = None
                    if known_registers:
                        for name, reg in known_registers.config_registers.items():
                            if reg.growatt.register_no == register_no:
                                config_name = name
                                register = reg
                                if reg.growatt.data.data_type == "INT":
                                    try:
                                        value = int(value)
                                    except (TypeError, ValueError):
                                        LOG.debug(
                                            "Invalid integer config value for %s reg=%s",
                                            cfg["device_id"],
                                            register_no,
                                        )
                                        value = None
                                break

                    if value is None:
                        # A malformed TLV must not hide other entries in the
                        # same response, particularly R76 Wi-Fi signal.
                        continue

                    if register_no in (4, 76):
                        value = self._validated_config_measurement(
                            cfg["device_id"], register_no, value,
                        )
                        if value is None:
                            # Reject invalid device metadata as well as HA state.
                            # Continue processing other entries from this packet.
                            continue

                    metadata_field = {
                        "software_version": "sw_version",
                        "hardware_version": "hw_version",
                        "data_interval": "data_interval",
                        "local_ip": "local_ip",
                        "wifi_signal_strength": "wifi_signal",
                    }.get(config_name)
                    if metadata_field:
                        metadata_config = model.DeviceConfig(
                            serial_number=cfg["device_id"],
                            **{metadata_field: str(value)},
                        )
                        try:
                            self.on_config(cfg["device_id"], metadata_config)
                            if metadata_field == "wifi_signal":
                                mapped_neo = self._ptq_for_raq.get(cfg["device_id"])
                                if mapped_neo:
                                    neo_wifi_config = model.DeviceConfig(
                                        serial_number=mapped_neo,
                                        wifi_signal=str(value),
                                    )
                                    callback = self.on_derived_config or self.on_config
                                    callback(mapped_neo, neo_wifi_config)
                        except Exception as exc:
                            LOG.warning("Could not update device metadata for %s register %s (%s)", cfg["device_id"], register_no, type(exc).__name__)

                    if register_no in (17, 18):
                        from grobro.cloud_setup.local_endpoint_probe import note_config_reply
                        note_config_reply(cfg["device_id"], register_no, value)

                    # Preserve live readback topics, but retain only known,
                    # exposed values. Never expose the datalogger password.
                    retain = bool(register and getattr(getattr(register, "homeassistant", None), "publish", False))
                    if register_no == 7:
                        value, retain = "", True  # remove a legacy retained secret
                    try:
                        self._publish_config_state(
                            cfg["device_id"], register_no, value, retain=retain,
                            source="compound config telegram" if is_compound else "single-register response",
                        )
                    except Exception as exc:
                        LOG.warning("Could not publish config readback for %s register %s (%s)", cfg["device_id"], register_no, type(exc).__name__)

                    # The device answered regardless of local MQTT publication.
                    # Advance reads and process the remaining compound entries.
                    if self.on_config_read_response:
                        try:
                            self.on_config_read_response(
                                cfg["device_id"],
                                register_no,
                            )
                        except Exception as exc:
                            LOG.warning("Could not advance config reads for %s register %s (%s)", cfg["device_id"], register_no, type(exc).__name__)
                return

            # Config WRITE response (280)
            if msg_type == 280:
                cfg = parser.parse_config_ack(unscrambled)
                ack_device_id = cfg["device_id"]
                parsed_register = cfg["register_no"]
                with self._pending_config_lock:
                    pending = self._pending_config_writes.get(ack_device_id)
                    if _config_register_name(ack_device_id, parsed_register):
                        register_no = parsed_register
                        if pending and parsed_register in pending:
                            pending.remove(parsed_register)
                    elif pending:
                        register_no = pending.popleft()
                        LOG.debug(
                            "%s config acknowledgement reported unknown register %s; "
                            "matched it to the pending Better GroBro write for register %s",
                            _device_label(ack_device_id),
                            parsed_register,
                            register_no,
                        )
                    else:
                        register_no = parsed_register

                    if pending is not None and not pending:
                        self._pending_config_writes.pop(ack_device_id, None)
                LOG.info(
                    "%s -> Better GroBro: setting accepted for %s",
                    _device_label(ack_device_id),
                    _config_register_label(
                        ack_device_id,
                        register_no,
                    ),
                )
                return

            # NOAH/NEXA Smart Meter (EcoTracker, Shelly etc.) JSON data (0x6F64)
            if msg_type == 0x6F64:
                smart_meter = parser.parse_noah_6f64(unscrambled)
                smart_meter_device_id = smart_meter["device_id"]
                smart_meter_data = smart_meter["data"]
                if callable(self.on_smart_meter):
                    self.on_smart_meter(smart_meter_device_id, smart_meter_data)
                    return
                LOG.debug(
                    "Smart Meter data for %s: %s",
                    smart_meter_device_id,
                    smart_meter_data,
                )

                if self._smart_meter_state_cache.get(smart_meter_device_id) == smart_meter_data:
                    LOG.debug(
                        "Smart Meter state unchanged for %s, skipping publish",
                        smart_meter_device_id,
                    )
                    return

                topic = (
                    f"{HA_BASE_TOPIC}/sensor/grobro/"
                    f"{smart_meter_device_id}/smart_meter/state"
                )
                result = _publish_checked(
                    self._client,
                    topic,
                    smart_meter_data,
                    retain=False,
                )
                if publish_succeeded(result):
                    self._smart_meter_state_cache[smart_meter_device_id] = smart_meter_data
                return

            # NOAH/NEXA-specific message types (FE19 config, 0103 holding regs, etc.)
            noah_msg = parser.parse_noah_message(unscrambled)
            if noah_msg and noah_msg.get("message_type") == 0xFE19:
                if model.uses_noah_protocol(device_id):
                    config = noah_msg.get("config")
                    if config and config.serial_number:
                        LOG.info(
                            "%s -> Better GroBro: device information received (software %s)",
                            _device_label(config.serial_number),
                            config.sw_version or "unknown",
                        )
                        self.on_config(device_id, config)
                        return

            # 0x0103 uses a NOAH/NEO-specific payload with an embedded device
            # identifier and optional embedded register block. It is not a
            # generic Modbus block starting directly after the common header.
            # Keep 0x0103 out of the generic Modbus path; optional diagnostics
            # consume the already-decoded result directly.
            if noah_msg and noah_msg.get("message_type") == 0x0103:
                # NOAH embeds a full serial at offset 38. Captured NEO 0x0103
                # packets instead embed a zero-padded *suffix* of their own
                # header/topic serial (e.g. the last ten characters). Without
                # recognizing the suffix the generic parser reads ASCII serial
                # bytes as an impossible Modbus block range.
                embedded_id = noah_msg.get("device_id", "")
                header_id = unscrambled[8:38].rstrip(b"\x00").decode(
                    "ascii", errors="ignore"
                )
                neo_embedded_suffix = (
                    device_id.startswith("QMN")
                    and header_id == device_id
                    and isinstance(embedded_id, str)
                    and 8 <= len(embedded_id) < len(device_id)
                    and device_id.endswith(embedded_id)
                )
                if model.is_known_device(embedded_id) or neo_embedded_suffix:
                    if REGISTER_CAPTURE_ENABLED:
                        capture_noah_0103(unscrambled, noah_msg)
                    LOG.debug("Handled NOAH/NEO 0x0103 message for %s", device_id)
                    # Full matching metadata identifies the verified addressed dump.
                    # Keep unknown/suffix-only legacy packets diagnostic-only.
                    if not (header_id == device_id and embedded_id == device_id
                            and unscrambled[38:68].rstrip(b"\x00") == unscrambled[8:38].rstrip(b"\x00")):
                        return

            # NEO function-6 write acknowledgements use register/status/value
            # rather than a standard register-block response. Only confirmed
            # (status=0) values may update the Home Assistant state.
            if (
                device_id.startswith("QMN")
                and len(unscrambled) >= 8
                and unscrambled[7] == GrowattModbusFunction.PRESET_SINGLE_REGISTER
            ):
                write_message = GrowattModbusMessage.parse_grobro(unscrambled)
                if (
                    write_message is not None
                    and write_message.function == GrowattModbusFunction.PRESET_SINGLE_REGISTER
                    and write_message.write_ack is not None
                ):
                    ack = write_message.write_ack
                    if ack.status == 0:
                        registers = _known_registers_for_device(device_id)
                        if registers:
                            for name, register in registers.holding_registers.items():
                                if register.growatt is None or register.growatt.position.register_no != ack.register_no:
                                    continue
                                value = register.growatt.data.parse(ack.value.to_bytes(2, "big"))
                                if name == "output_power_limit":
                                    value = _normalize_neo_output_power_limit(value)
                                if value is not None:
                                    if register.homeassistant.type == "switch":
                                        value = "ON" if value == 1 else "OFF"
                                    self.on_holding_register_input(HomeAssistantHoldingRegisterInput(
                                        device_id=device_id,
                                        payload=[HomeAssistantHoldingRegisterValue(name=name, value=value, register=register.homeassistant)],
                                    ))
                                break
                    return

            # Generic modbus message
            modbus_message = GrowattModbusMessage.parse_grobro(unscrambled)
            if REGISTER_CAPTURE_ENABLED:
                capture_modbus_message(modbus_message)
            LOG.debug("Received modbus message: %s", modbus_message)

            if modbus_message:
                ptq_device_id = self._ptq_for_raq.get(device_id)
                modbus_device_id = ptq_device_id or device_id
                known_registers = _known_registers_for_device(modbus_device_id)
                if not known_registers:
                    LOG.info(
                        "Ignoring data from unrecognized Growatt device %s",
                        device_id,
                    )
                    return

                if modbus_message.function in (
                    GrowattModbusFunction.READ_SINGLE_REGISTER,
                    GrowattModbusFunction.READ_HOLDING_REGISTER,
                ):
                    state = HomeAssistantHoldingRegisterInput(device_id=modbus_device_id)
                    for name, register in known_registers.holding_registers.items():
                        if register.growatt is None:
                            continue
                        data_raw = modbus_message.get_data(register.growatt.position)
                        if data_raw is None:
                            continue
                        value = register.growatt.data.parse(data_raw)
                        if modbus_device_id.startswith("QMN") and name == "output_power_limit":
                            value = _normalize_neo_output_power_limit(value)
                        if value is None:
                            continue
                        if register.homeassistant.type == "switch":
                            value = "ON" if value == 1 else "OFF"
                        if register.homeassistant.type == "select":
                            LOG.info(
                                "SELECT TRACE device_response %s/%s register=%s function=%s reported=%r",
                                _device_label(modbus_device_id), name,
                                register.growatt.position.register_no,
                                modbus_message.function, value,
                            )
                        state.payload.append(
                            HomeAssistantHoldingRegisterValue(
                                name=name,
                                value=value,
                                register=register.homeassistant,
                            )
                        )
                    if state.payload:
                        self.on_holding_register_input(state)
                    return

                if modbus_message.function == GrowattModbusFunction.READ_INPUT_REGISTER:
                    state = HomeAssistantInputRegister(device_id=modbus_device_id)
                    for name, register in known_registers.input_registers.items():
                        data_raw = modbus_message.get_data(register.growatt.position)
                        value = register.growatt.data.parse(data_raw)
                        if value is None:
                            continue
                        # Workaround for broken NEO night messages with impossible PV power.
                        if (
                            name == "Ppv"
                            and isinstance(value, (int, float))
                            and value > 1_000_000
                        ):
                            LOG.debug("Dropping bad payload: %s", device_id)
                            return
                        state.payload[name] = value
                    if state.payload:
                        self.on_input_register(state)
                    return

                return

            if LOG.isEnabledFor(logging.DEBUG):
                LOG.debug("Unknown msg_type %s: %s", msg_type, unscrambled.hex())
        except (struct.error, TypeError, ValueError, KeyError) as exc:
            LOG.error("Received an unreadable device message on %s (%s)", msg.topic, exc)
        except Exception as exc:
            LOG.exception("Unexpected error while processing device data from %s (%s)", msg.topic, exc)

    @diagnostic_scope
    def __on_message_forward_client(self, client, userdata, msg: MQTTMessage):
        if getattr(self, "_forward_stopped", False):
            return
        LOG.debug("Received Growatt forward message: %s: %s", msg.topic, msg.payload)
        if DUMP_MESSAGES:
            dump_message_binary(msg.topic, msg.payload)
        try:
            device_id = _extract_device_id(msg.topic)
            if not device_id:
                return

            unscrambled = parser.unscramble(msg.payload)
            if NOAH_TRAFFIC_CAPTURE_ENABLED and model.uses_noah_protocol(device_id):
                capture_noah_mqtt_traffic(
                    device_id=device_id,
                    direction="cloud_to_grobro",
                    topic=msg.topic,
                    payload=msg.payload,
                    decoded=unscrambled,
                    qos=getattr(msg, "qos", None),
                    retain=getattr(msg, "retain", None),
                    forwarded_for=get_property(msg, "forwarded-for"),
                )
            if len(unscrambled) < 8:
                LOG.debug("Ignoring truncated Growatt cloud message for %s", device_id)
                return
            if LOG.isEnabledFor(logging.DEBUG):
                LOG.debug("Received Growatt forward: %s %s", msg.topic, unscrambled.hex(" "))

            cloud_policy = _current_cloud_policy()
            if not cloud_policy.allows_device(device_id):
                LOG.debug(
                    "Dropping Growatt message for device %s not allowed by cloud policy",
                    device_id,
                )
                return

            cloud_status.received()
            # Cloud configuration filtering belongs in the Cloud -> device path.
            cloud_msg_type = struct.unpack_from(">H", unscrambled, 6)[0]

            # Config register reads (0x0119) can be issued periodically by
            # Growatt Cloud. Log the requested register at INFO so these reads
            # can be distinguished from Better GroBro's own explicit reads.
            if cloud_msg_type == 0x0119 and len(unscrambled) >= 42:
                cloud_register = struct.unpack_from(">H", unscrambled, 40)[0]
                LOG.info(
                    "Growatt Cloud -> %s: request config %s",
                    _device_label(device_id),
                    _config_register_label(device_id, cloud_register),
                )
            if cloud_policy.should_block_cloud_message(cloud_msg_type):
                LOG.warning(
                    "Growatt Cloud -> %s: settings change blocked by Better GroBro",
                    _device_label(device_id),
                )
                return

            LOG.debug("Forwarding message from Growatt for client %s", device_id)
            topic = msg.topic.split("/")[0] + "/33/" + device_id
            _publish_checked(
                self._client,
                topic,
                payload=msg.payload,
                qos=msg.qos,
                retain=msg.retain,
                properties=MQTT_PROP_FORWARD_GROWATT,
            )
        except (struct.error, TypeError, ValueError) as exc:
            LOG.error("Received an unreadable message from Growatt Cloud (%s)", exc)
        except Exception as exc:
            LOG.exception("Unexpected error while handling Growatt Cloud data (%s)", exc)

    def __publish_to_growatt_server(
        self,
        client_id: str,
        topic: str,
        payload: bytes,
        qos: int,
        retain: bool,
    ) -> None:
        # Match upstream GroBro: hand each live packet directly to Paho.
        # Better GroBro does not keep a backlog or replay failed packets.
        client = self.__connect_to_growatt_server(client_id)
        if client is not None:
            # In builtin mode the TLS listener must never wait for cloud DNS/TLS.
            # Do not enqueue packets during a reconnect. QoS 0 prevents Paho
            # from replaying unacknowledged packets across reconnects.
            if getattr(self, "_async_cloud", False):
                if not client.is_connected():
                    return
                qos = 0
            result = client.publish(topic, payload=payload, qos=qos, retain=retain)
            rc = getattr(result, "rc", None)
            if rc is None:
                try:
                    rc = result[0]
                except (TypeError, IndexError, KeyError):
                    rc = None
            if rc == mqtt.MQTT_ERR_SUCCESS:
                cloud_status.sent()
            # Keep diagnostics outside the forwarding decision and never retry a packet here.
            if NOAH_TRAFFIC_CAPTURE_ENABLED and model.uses_noah_protocol(client_id):
                try:
                    capture_noah_mqtt_traffic(
                        device_id=client_id,
                        direction="grobro_to_cloud",
                        topic=topic,
                        payload=payload,
                        decoded=parser.unscramble(payload),
                        qos=qos,
                        retain=retain,
                        publish_rc=int(rc) if isinstance(rc, int) else None,
                        publish_mid=getattr(result, "mid", None),
                    )
                except Exception:
                    LOG.debug("Cloud outbound diagnostic capture failed", exc_info=True)

    # Setup Growatt MQTT broker using Robert Zaage's synchronous sequence.
    def __connect_to_growatt_server(self, client_id):
        with self._forward_lifecycle_lock:
            if self._forward_stopped:
                return None
            key = f"forward_client_{client_id}"
            if key not in self._forward_clients:
                LOG.info("%s: connecting to Growatt Cloud", _device_label(client_id))
                client = mqtt.Client(
                    client_id=client_id,
                    callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                )
                client.tls_set(cert_reqs=ssl.CERT_NONE)
                client.tls_insecure_set(True)
                client.on_message = self.__on_message_forward_client

                def on_cloud_connect(_client, _userdata, _flags, reason_code, _properties):
                    if self._forward_stopped:
                        return
                    if not getattr(reason_code, "is_failure", reason_code != 0):
                        if self._async_cloud:
                            result = _client.subscribe(f"+/{client_id}")
                            if not publish_succeeded(result):
                                cloud_status.disconnected(client_id)
                                return
                        cloud_status.connected(client_id)
                    else:
                        cloud_status.disconnected(client_id)

                def on_cloud_disconnect(_client, _userdata, _flags, _reason_code, _properties):
                    cloud_status.disconnected(client_id)

                client.on_connect = on_cloud_connect
                client.on_disconnect = on_cloud_disconnect
                cloud_status.connecting(client_id)
                try:
                    if self._async_cloud:
                        client.reconnect_delay_set(min_delay=1, max_delay=60)
                        client.max_queued_messages_set(1)
                        client.on_connect_fail = lambda *_: cloud_status.disconnected(client_id) if not self._forward_stopped else None
                        client.connect_async(
                            self._forward_mqtt_config.host,
                            self._forward_mqtt_config.port,
                            60,
                        )
                    else:
                        client.connect(
                            self._forward_mqtt_config.host,
                            self._forward_mqtt_config.port,
                            60,
                        )
                        client.subscribe(f"+/{client_id}")
                    started = client.loop_start()
                    if isinstance(started, int) and started != mqtt.MQTT_ERR_SUCCESS:
                        raise RuntimeError(f"Cloud MQTT loop could not start: {started}")
                except Exception:
                    cloud_status.disconnected(client_id)
                    try:
                        client.disconnect()
                    except Exception:
                        LOG.exception("Could not clean up a failed cloud connection")
                    raise
                self._forward_clients[key] = client
            return self._forward_clients[key]


def dump_message_binary(topic, payload):
    """Compatibility entrypoint for the centralized raw MQTT JSONL dump."""
    dump_message_jsonl(DUMP_DIR, topic, payload)


def get_property(msg, prop) -> str | None:
    properties = getattr(msg, "properties", None)
    if properties is None:
        return None

    # Paho MQTT v5 exposes UserProperty directly. This avoids building a full
    # JSON representation for the common per-message forwarded-for check.
    user_properties = getattr(properties, "UserProperty", None)
    if isinstance(user_properties, (list, tuple)):
        for entry in user_properties:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            key, value = entry
            if key == prop:
                return value
        return None

    # Compatibility fallback for mocks/older property implementations.
    try:
        data = properties.json()
    except (AttributeError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for entry in data.get("UserProperty", []) or []:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        key, value = entry
        if key == prop:
            return value
    return None
