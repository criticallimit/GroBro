from __future__ import annotations

import os
import json
import logging
import time
from threading import Timer
from typing import Callable, Optional
from collections import deque

import paho.mqtt.client as mqtt

import grobro.model as model
from grobro.model.growatt_registers import (
    HomeAssistantInputRegister,
    HomeAssistantHoldingRegisterInput,
    GroBroRegisters,
)
from grobro.model.modbus_message import GrowattModbusFunction
from grobro.model.modbus_function import (
    GrowattModbusFunctionSingle,
)
from grobro.ha.discovery_payload import build_discovery_payload
from grobro.ha.register_helpers import (
    _get_bat_number as _get_bat_number,
    iter_command_registers as iter_command_registers,
)
from grobro.ha.localization import runtime_language
from grobro.model.mqtt_config import publish_succeeded, subscription_rejected
from grobro.ha.timer_runtime import runtime_lock, guard_runtime

HA_BASE_TOPIC = os.getenv("HA_BASE_TOPIC", "homeassistant")
AVAILABILITY_SENSOR = os.getenv("AVAILABILITY_SENSOR", "False").lower() == "true"


def _effective_device_timeout(value: int) -> int:
    """Never leave HA measurement entities indefinitely available when telemetry stops."""
    return value if value > 0 else 120


DEVICE_TIMEOUT = _effective_device_timeout(int(os.getenv("DEVICE_TIMEOUT", 120)))
MAX_SLOTS = int(os.getenv("MAX_SLOTS", "1"))
MAX_BAT_RAW = os.getenv("MAX_BAT", "auto")
try:
    MAX_BAT: int | str = int(MAX_BAT_RAW)
except ValueError:
    MAX_BAT = MAX_BAT_RAW
KEEP_BATTERY_POSITION = os.getenv("KEEP_BATTERY_POSITION", "False").lower() == "true"
LOG = logging.getLogger(__name__)

_MAX_BAT_CACHE: dict[str, int] = {}

# ------------------- Helpfunctions -------------------

def _normalize_mac_address(value: object) -> str | None:
    """Normalize a valid MAC address to Home Assistant's canonical form."""
    if value is None:
        return None

    text = str(value).strip().lower()
    if not text:
        return None

    compact = text.replace(":", "").replace("-", "").replace(".", "")
    if len(compact) != 12 or any(ch not in "0123456789abcdef" for ch in compact):
        return None

    return ":".join(compact[index : index + 2] for index in range(0, 12, 2))


def _detect_bat_count(payload: dict) -> int:
    """Return the reported/observed logical battery count without guessing four."""
    bat_cnt = payload.get("bat_cnt")
    if isinstance(bat_cnt, int) and 1 <= bat_cnt <= 4:
        return bat_cnt

    nexa_count = payload.get("batteryPackageQuantity")
    if (
        isinstance(nexa_count, (int, float))
        and not isinstance(nexa_count, bool)
        and float(nexa_count).is_integer()
        and 1 <= int(nexa_count) <= 4
    ):
        return int(nexa_count)

    count = 1
    for bat_num in range(2, 5):
        value = payload.get(f"bat{bat_num}_ser_part_1")
        if value is not None and str(value).strip("\x00 "):
            count = bat_num
    return count


def _resolve_max_bat(device_id: str, payload: dict | None = None) -> int:
    if isinstance(MAX_BAT, int):
        return max(1, min(4, MAX_BAT))
    if payload is not None:
        count = _detect_bat_count(payload)
        # Auto mode remembers the largest confirmed stack; a short disconnect
        # must not delete entities assigned to stable battery serial numbers.
        count = max(count, _MAX_BAT_CACHE.get(device_id, 1))
        _MAX_BAT_CACHE[device_id] = count
        return count
    return _MAX_BAT_CACHE.get(device_id, 1)


def get_known_registers(device_id: str) -> Optional[GroBroRegisters]:
    """Compatibility wrapper around the central device-family registry."""
    return model.get_known_registers(device_id)


def get_device_type_name(device_id: str) -> str:
    """Compatibility wrapper around the central device-family registry."""
    return model.get_device_type_name(device_id)


def _device_label(device_id: str) -> str:
    return f"{get_device_type_name(device_id)} {device_id}"


def _config_register_label(device_id: str, register_no: int) -> str:
    known_registers = get_known_registers(device_id)
    if known_registers:
        for name, reg in known_registers.config_registers.items():
            if reg.growatt.register_no == register_no:
                display_name = getattr(reg.homeassistant, "name", None) or name
                return f'"{display_name}" (register {register_no})'
    return f"register {register_no}"


def map_enum_value(reg, value):
    """Wandelt ENUM-INT_MAP-Werte in Klartext um (falls vorhanden)."""
    try:
        data = getattr(reg.growatt, "data", None)
        if not data or getattr(data, "data_type", None) != "ENUM":
            return value
        enum_opts = getattr(data, "enum_options", None)
        if not enum_opts or getattr(enum_opts, "enum_type", None) != "INT_MAP":
            return value
        return enum_opts.values.get(str(value), enum_opts.values.get(value, str(value)))
    except Exception as e:
        LOG.warning("Enum mapping failed for %s=%s: %s", reg, value, e)
        return value


def make_modbus_command(device_id: str, func: GrowattModbusFunction, register_no: int, value: Optional[int] = None) -> GrowattModbusFunctionSingle:
    """Erzeugt einen GrowattModbusFunctionSingle-Befehl."""
    return GrowattModbusFunctionSingle(
        device_id=device_id,
        function=func,
        register=register_no,
        value=value if value is not None else register_no,
    )


def _command_subscriptions() -> list[tuple[str, int]]:
    """Return command topics plus the Home Assistant birth/status topic."""
    subscriptions = [
        (f"{HA_BASE_TOPIC}/{cmd_type}/grobro/+/+/{action}", 0)
        for cmd_type in ("number", "time", "button", "switch", "select", "config")
        for action in ("set", "read")
    ]
    subscriptions.append((f"{HA_BASE_TOPIC}/status", 0))
    return subscriptions


# ------------------- Client-Class -------------------

class Client:
    on_command: Optional[Callable[[GrowattModbusFunctionSingle], None]] = None
    on_config_command: Optional[Callable[[str, int, str], None]] = None
    on_config_read: Optional[Callable[[str, int], None]] = None
    config_reads_ready: Optional[Callable[[], bool]] = None
    on_config_read_response: Callable[[str, int], None] | None = None

    _client: mqtt.Client
    def __init__(self, mqtt_config: model.MQTTConfig):
        # Runtime state belongs to the client instance. Keeping it here avoids
        # class-level mutable caches and a separate initialization wrapper.
        from grobro.ha.cleanup import initialize_instance_state
        initialize_instance_state(self)
        from grobro.ha.meter_runtime import ExternalMeter
        self._external_meter = ExternalMeter.from_env()
        self._external_meter_timer = None
        self._entity_meter_reader = None
        self._load_first = None
        self._load_first_settings_pending = False
        self._load_first_enabled = os.getenv("METER_LOAD_FIRST", "").lower() == "true"
        if self._external_meter:
            if model.is_family(self._external_meter.device, "noah"):
                from grobro.ha.load_first_runtime import LoadFirstController
                try:
                    interval = int(os.getenv("METER_INTERVAL", "9"))
                    if not 5 <= interval <= 20:
                        raise ValueError("out of range")
                except ValueError:
                    LOG.warning("Invalid METER_INTERVAL; using 9 seconds")
                    interval = 9
                self._load_first = LoadFirstController(
                    only_pv=os.getenv("METER_ONLY_PV", "").lower() == "true",
                    interval=interval)
            elif self._load_first_enabled:
                LOG.warning("Load First meter regulation supports NOAH only; meter disabled")
                self._external_meter = None

        # Setup target MQTT client for publishing
        LOG.info(
            "Connecting Better GroBro to Home Assistant MQTT at %s:%s",
            mqtt_config.host,
            mqtt_config.port,
        )

        client_id_suffix = os.getenv("MQTT_CLIENT_SUFFIX", "")
        client_id = f"grobro-ha{('-' + client_id_suffix) if client_id_suffix else ''}"

        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id
        )
        self._bridge_availability_topic = f"{HA_BASE_TOPIC}/grobro/{client_id}/availability"
        self._client.will_set(self._bridge_availability_topic, "offline", qos=1, retain=True)

        if mqtt_config.username:
            self._client.username_pw_set(mqtt_config.username, mqtt_config.password)
        mqtt_config.configure_tls(self._client)

        # Register callbacks before connecting so the initial connect and every
        # later reconnect use exactly the same subscription/bootstrap path.
        self._client.on_message = self.__on_message
        self._client.on_connect = self.__on_connect
        self._client.on_connect_fail = self.__on_connect_fail
        self._client.on_disconnect = self.__on_disconnect
        self._client.on_subscribe = self.__on_subscribe
        self._client.connect_async(mqtt_config.host, mqtt_config.port, 60)

        # Restore persisted device configs once, keyed by MQTT device id from
        # the filename. This preserves gateway/device identity across restarts.
        from grobro.ha.config_runtime import restore_config_cache_by_filename
        restore_config_cache_by_filename(self)

        self._neo_pv_count: dict[str, int] = {}

    # ------------------- Lifecycle -------------------

    def start(self):
        self._stopped = False
        result = self._client.loop_start()
        if isinstance(result, int) and result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Could not start MQTT network loop (error code {result})")

        # Stable background services are scheduled directly instead of wrapping
        # Client.start() from multiple runtime modules.
        from grobro.ha.neo_power_runtime import schedule_known_neo_state_probe
        from grobro.ha.time_sync_runtime import schedule_next_time_sync

        schedule_known_neo_state_probe(self)
        schedule_next_time_sync(self)
        self.__schedule_periodic_read_all()
        self.__schedule_external_meter()
        self.__start_entity_meter_reader()

    def stop(self):
        from grobro.ha.timer_runtime import cancel_runtime_timers

        try:
            with runtime_lock(self):
                self._stopped = True
                self.__stop_entity_meter_reader()
                self.__stop_external_meter()
                from grobro.ha.sensor_cache import flush
                flush(self, force=True)
                with self._config_read_lock, self._device_timer_lock:
                    cancel_runtime_timers(self)
                self.__publish_offline_devices()
                result = self._client.publish(self._bridge_topic(), "offline", qos=1, retain=True)
                if publish_succeeded(result) and hasattr(result, "wait_for_publish"):
                    try:
                        result.wait_for_publish(timeout=2)
                    except (RuntimeError, ValueError):
                        pass
        finally:
            try:
                self._client.disconnect()
            finally:
                self._client.loop_stop()

    def _bridge_topic(self):
        return getattr(self, "_bridge_availability_topic", f"{HA_BASE_TOPIC}/grobro/grobro-ha/availability")

    def __publish_offline_devices(self):
        # A device can have emitted live telemetry before its full config was
        # cached. Include such devices when invalidating retained HA states.
        from grobro.ha.device_inventory import get_device_inventory
        known_ids = set(self._config_cache)
        known_ids.update(item["device_id"] for item in get_device_inventory())
        for device_id in sorted(known_ids):
            try:
                self.__publish_availability(device_id, False)
            except Exception:
                LOG.exception("Could not publish offline availability for %s", device_id)

    def __publish_bridge_online(self):
        was_pending = getattr(self, "_bridge_online_pending", False)
        self._bridge_online_pending = True
        try:
            result = self._client.publish(self._bridge_topic(), "online", qos=1, retain=True)
        except Exception:
            if not was_pending:
                LOG.exception("Could not publish bridge availability; will retry on device activity")
            return False
        self._bridge_online_pending = not publish_succeeded(result)
        return not self._bridge_online_pending

    # ------------------- Config Handling -------------------

    @guard_runtime
    def set_derived_config(self, device_id: str, config: model.DeviceConfig):
        """Apply gateway-derived metadata without pretending the inverter replied."""
        return self.set_config(device_id, config, mark_activity=False)

    @guard_runtime
    def set_config(self, device_id: str, config: model.DeviceConfig, *, mark_activity: bool = True):
        from grobro.ha.config_runtime import _merge_config, persisted_runtime_data, discovery_config_data, load_persisted_config, persist_device_config
        from grobro.ha.device_inventory import observe_device, observe_wifi_signal

        observe_device(device_id)
        observe_wifi_signal(device_id, getattr(config, "wifi_signal", None))
        if mark_activity and hasattr(self, "_client") and hasattr(self, "_device_last_seen"):
            self.__refresh_device_activity(device_id)

        config_path = f"config_{device_id}.json"
        existing_config = load_persisted_config(self, config_path)
        previous_config = self._config_cache.get(device_id) or existing_config
        effective_config = _merge_config(previous_config, config)

        current_stable_data = persisted_runtime_data(effective_config)
        disk_stable_data = persisted_runtime_data(existing_config)
        discovery_changed = discovery_config_data(previous_config) != discovery_config_data(effective_config)

        needs_sensitive_cleanup = bool(
            existing_config
            and (
                getattr(existing_config, "password", None) is not None
                or getattr(existing_config, "raw", None) is not None
            )
        )

        if (
            existing_config is None
            or needs_sensitive_cleanup
            or disk_stable_data != current_stable_data
        ):
            if persist_device_config(self, device_id, effective_config):
                LOG.info("%s: saved updated device information", _device_label(device_id))
        else:
            LOG.debug("Device metadata unchanged for %s; skipping config save", device_id)

        self._config_cache[device_id] = effective_config
        # Gateway-projected metadata must not start a full inverter config read.
        # Direct device config still uses the existing automatic refresh path.
        if mark_activity:
            self.__refresh_config_if_needed(device_id)
        if not discovery_changed and device_id in self._discovery_cache:
            LOG.debug("No discovery-relevant config change for %s", device_id)
            return

        if device_id in self._discovery_cache:
            self._discovery_cache.remove(device_id)
        getattr(self, "_discovery_signature", {}).pop(device_id, None)
        getattr(self, "_discovery_payload_cache", {}).pop(device_id, None)
        getattr(self, "_migration_done", set()).discard(device_id)
        self.__publish_device_discovery(device_id)

    # ------------------- Publishing -------------------

    def _publish_discovery_message(self, topic, payload=None, *args, **kwargs):
        """Publish discovery with Better GroBro cleanup applied directly."""
        from grobro.ha.discovery_runtime import (
            build_discovery_repair_payload,
            clean_discovery_payload,
            clear_legacy_component_discovery,
            configured_serial,
        )
        from grobro.ha.firmware_runtime import _apply_firmware_discovery

        base = HA_BASE_TOPIC
        prefix = f"{base}/device/"
        suffix = "/config"
        is_device_config = topic.startswith(prefix) and topic.endswith(suffix)
        device_id = topic[len(prefix) : -len(suffix)] if is_device_config else None

        if device_id is None:
            state_prefix = f"{base}/grobro/"
            if topic.startswith(state_prefix):
                device_id = topic[len(state_prefix):].split("/", 1)[0]

        if not device_id:
            return self._client.publish(topic, payload, *args, **kwargs)

        repair_done = getattr(self, "_better_312_discovery_repair_done", None)
        if repair_done is None:
            repair_done = set()
            self._better_312_discovery_repair_done = repair_done

        legacy_cleanup_done = getattr(self, "_legacy_discovery_cleanup_done", None)
        if legacy_cleanup_done is None:
            legacy_cleanup_done = set()
            self._legacy_discovery_cleanup_done = legacy_cleanup_done

        if is_device_config and payload:
            try:
                data = json.loads(payload)
                clean_data = clean_discovery_payload(self, device_id, data)

                firmware_version = getattr(
                    self,
                    "_composed_firmware_cache",
                    {},
                ).get(device_id)
                _apply_firmware_discovery(device_id, clean_data, firmware_version)

                if device_id not in repair_done:
                    repair_payload = json.dumps(
                        build_discovery_repair_payload(device_id, clean_data),
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    repair_result = self._client.publish(
                        topic,
                        repair_payload,
                        *args,
                        **kwargs,
                    )
                    if publish_succeeded(repair_result):
                        repair_done.add(device_id)

                payload = json.dumps(
                    clean_data,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            except (TypeError, ValueError):
                pass

        if topic == f"{base}/grobro/{device_id}/serial":
            payload = configured_serial(self, device_id)

        if topic == f"{base}/grobro/{device_id}/sw_version":
            config = getattr(self, "_config_cache", {}).get(device_id)
            sw_version = getattr(config, "sw_version", None) if config else None
            if not sw_version:
                return None
            payload = sw_version

        result = self._client.publish(topic, payload, *args, **kwargs)

        if is_device_config and payload and publish_succeeded(result) and device_id not in legacy_cleanup_done:
            cleanup_succeeded = clear_legacy_component_discovery(
                self._client.publish,
                device_id,
            )
            result = self._client.publish(topic, payload, *args, **kwargs)
            if cleanup_succeeded is False:
                return (mqtt.MQTT_ERR_UNKNOWN, None)
            if publish_succeeded(result):
                legacy_cleanup_done.add(device_id)

        return result

    @guard_runtime
    def publish_input_register(self, state: HomeAssistantInputRegister):
        """Publish one telemetry packet through the optimized HA hot path."""
        from types import SimpleNamespace

        from grobro.ha.battery_position import (
            prepare_battery_payload,
        )
        from grobro.ha.device_inventory import observe_device, observe_telemetry, observe_wifi_signal
        from grobro.ha.firmware_runtime import (
            _firmware_part_names_for_device,
            _invalidate_discovery_for_firmware_change,
            _supports_combined_firmware,
            compose_combined_firmware,
        )
        from grobro.ha.neo_power_runtime import request_initial_neo_inverter_power
        from grobro.ha.performance import (
            _BAT_SERIAL_GROUPS,
            _prepare_payload,
            _register_rules,
            _should_publish_state,
            _should_serialize_state,
        )

        LOG.debug("HA: publish: %s", state)
        device_id = state.device_id
        from grobro.ha.config_runtime import retry_pending_device_config
        retry_pending_device_config(self, device_id)
        self.__refresh_config_if_needed(device_id)
        state_payload = state.payload
        controller = getattr(self, "_load_first", None)
        if controller is not None and device_id == self._external_meter.device:
            now = time.monotonic()
            for key, name in (("tot_bat_soc_pct", "soc"), ("pv_tot_power", "pv")):
                if key in state_payload:
                    controller.observe(name, state_payload[key], now)
        observe_device(device_id)
        live_config = self._config_cache.get(device_id)
        if live_config is not None:
            observe_wifi_signal(device_id, getattr(live_config, "wifi_signal", None))
        if _supports_combined_firmware(device_id):
            config = self._config_cache.get(device_id)
            datalogger_version = getattr(config, "sw_version", None) if config else None
            firmware_version = compose_combined_firmware(
                state_payload,
                datalogger_version,
                _firmware_part_names_for_device(device_id),
            )
            if firmware_version:
                firmware_cache = getattr(self, "_composed_firmware_cache", None)
                if firmware_cache is None:
                    firmware_cache = {}
                    self._composed_firmware_cache = firmware_cache
                if firmware_cache.get(device_id) != firmware_version:
                    firmware_cache[device_id] = firmware_version
                    _invalidate_discovery_for_firmware_change(self, device_id)

                state_payload = dict(state_payload)
                state_payload["fw_version"] = firmware_version

        # Restore the last confirmed battery count before evaluating discovery.
        # The per-device measurement cache is separate from manual slot mapping.
        if device_id not in _MAX_BAT_CACHE and not isinstance(MAX_BAT, int):
            from grobro.ha.sensor_cache import saved_max_bat
            _MAX_BAT_CACHE[device_id] = saved_max_bat(self, device_id)

        stable_logical_max = 1
        if model.uses_noah_protocol(device_id):
            state_payload, stable_logical_max = prepare_battery_payload(
                self, device_id, state_payload, use_stable_auto=KEEP_BATTERY_POSITION,
            )

        effective_max_bat = _resolve_max_bat(device_id, state_payload)
        if stable_logical_max > effective_max_bat:
            effective_max_bat = stable_logical_max

        self.__detect_neo_pv_count(device_id, state_payload)
        try:
            self.__publish_device_discovery(device_id, effective_max_bat)
        except Exception:
            LOG.exception("Could not update discovery for %s; continuing with telemetry", device_id)
        self.__refresh_device_activity(device_id)

        known_registers = get_known_registers(device_id)
        rules = _register_rules(known_registers)
        prepared_state = (
            state
            if state_payload is state.payload
            else SimpleNamespace(device_id=device_id, payload=state_payload)
        )
        payload = _prepare_payload(
            self,
            prepared_state,
            effective_max_bat,
            known_registers,
            rules,
        )
        # The nameplate capacity is based only on an explicit pack count
        # in the current device frame, never on historical discovery slots.
        from grobro.ha.battery_capacity import SENSOR_KEY, current_battery_energy
        energy = current_battery_energy(device_id, state.payload)
        if energy is not None:
            payload[SENSOR_KEY] = energy

        # Share HA's validated values before serial fragments are combined below.
        observe_telemetry(device_id, payload, effective_max_bat)

        if rules[3]:
            expose_combined_battery_serials = model.is_family(device_id, "noah")
            for _bat_num, part_keys, combined_key in _BAT_SERIAL_GROUPS:
                parts = []
                for key in part_keys:
                    value = payload.pop(key, None)
                    if value is not None:
                        parts.append(str(value))
                if expose_combined_battery_serials:
                    combined = "".join(parts).strip()
                    if combined:
                        payload[combined_key] = combined
                    else:
                        payload.pop(combined_key, None)

        # Backfill only state-like measurements from the last twelve hours;
        # never publish cached output power/current as if it were live.
        from grobro.ha.sensor_cache import merge_state
        payload = merge_state(
            self, device_id, payload, known_registers,
            detected_bat_count=_detect_bat_count(state.payload),
            max_bat=effective_max_bat,
            preserve_assignment_gaps=(
                KEEP_BATTERY_POSITION
                and any(key.startswith("bat") and key.endswith("_serial") for key in payload)
            ),
        )

        from grobro.ha.device_inventory import observe_battery_cache
        observe_battery_cache(device_id, payload)

        if not _should_serialize_state(self, device_id, payload, commit=False):
            LOG.debug(
                "HA state unchanged for %s, skipping serialization and publish",
                device_id,
            )
            request_initial_neo_inverter_power(self, device_id)
            return

        payload_json = json.dumps(payload, separators=(",", ":"))
        if not _should_publish_state(self, device_id, payload_json, commit=False):
            LOG.debug("HA state unchanged for %s, skipping publish", device_id)
            request_initial_neo_inverter_power(self, device_id)
            return

        topic = f"{HA_BASE_TOPIC}/grobro/{device_id}/state"
        result = self._client.publish(topic, payload_json, retain=False)
        if not publish_succeeded(result):
            return
        _should_serialize_state(self, device_id, payload)
        _should_publish_state(self, device_id, payload_json)
        request_initial_neo_inverter_power(self, device_id)

    @guard_runtime
    def publish_holding_register_input(self, ha_input: HomeAssistantHoldingRegisterInput):
        """Publish changed holding-register states and refresh availability."""
        from grobro.ha.performance import _should_publish_holding_state

        try:
            LOG.debug("HA: publish: %s", ha_input)
            device_id = ha_input.device_id
            self.__refresh_device_activity(device_id)

            for value in ha_input.payload:
                controller = getattr(self, "_load_first", None)
                if controller is not None and device_id == self._external_meter.device:
                    name = {"slot1_power": "output", "slot1_mode": "mode",
                            "slot1_enabled": "enabled"}.get(value.name)
                    if name:
                        reading = value.value
                        if name == "output":
                            try:
                                reading = int(reading)
                            except (ValueError, TypeError, OverflowError):
                                reading = None
                        controller.observe(name, reading, time.monotonic())
                if not _should_publish_holding_state(
                    self,
                    device_id,
                    value.name,
                    value.value,
                    commit=False,
                ):
                    continue
                topic = (
                    f"{HA_BASE_TOPIC}/{value.register_def.type}/grobro/"
                    f"{device_id}/{value.name}/get"
                )
                try:
                    result = self._client.publish(topic, value.value, retain=True)
                except Exception:
                    LOG.exception("Could not publish holding state for %s setting %s; will retry", device_id, value.name)
                    continue
                if publish_succeeded(result):
                    if value.register_def.type == "select":
                        LOG.info(
                            "SELECT TRACE state %s/%s previous=%r reported=%r mqtt_state_published",
                            _device_label(device_id), value.name,
                            self._last_holding_state.get((device_id, value.name)),
                            value.value,
                        )
                    _should_publish_holding_state(self, device_id, value.name, value.value)
        except Exception as exc:
            LOG.error("HA: publish msg: %s", exc)

    # ------------------- MQTT Callback -------------------

    @guard_runtime
    def publish_config_register_value(self, device_id: str, register_no: int, value, *, retain=True):
        # R7 is the datalogger password. Clear old retained values without
        # changing the device request/response protocol or exposing the value.
        if register_no == 7:
            value, retain = "", True
        return self._client.publish(
            f"{HA_BASE_TOPIC}/config/grobro/{device_id}/{register_no}/get", value, retain=retain,
        )

    @guard_runtime
    def publish_smart_meter(self, device_id: str, payload: str):
        self.__refresh_device_activity(device_id)
        cache = getattr(self, "_smart_meter_state_cache", None)
        if cache is None:
            cache = self._smart_meter_state_cache = {}
        if cache.get(device_id) == payload:
            return None
        result = self._client.publish(
            f"{HA_BASE_TOPIC}/sensor/grobro/{device_id}/smart_meter/state", payload, retain=False,
        )
        if publish_succeeded(result):
            cache[device_id] = payload
        return result

    def __refresh_config_if_needed(self, device_id: str) -> None:
        # Only the wired source can declare automatic startup reads ready.
        if self.config_reads_ready and device_id not in self._config_refresh_started:
            try:
                self.__queue_all_config_reads(device_id)
            except (RuntimeError, OSError) as exc:
                LOG.warning("Could not schedule config refresh for %s (%s); will retry on device activity", device_id, type(exc).__name__)

    def __has_recent_device_activity(self, device_id: str) -> bool:
        """Reuse the device's established availability timeout; no new polling."""
        from grobro.ha.timer_runtime import effective_device_timeout

        last_seen = self._device_last_seen.get(device_id)
        return (
            last_seen is not None
            and 0 <= time.monotonic() - last_seen < effective_device_timeout(self, device_id)
        )

    @guard_runtime
    def handle_source_ready(self) -> None:
        """Restart interrupted reads after the source broker acknowledges c/#."""
        self.__reset_config_read_state()
        # An earlier NEO power read may have been lost with the source connection.
        # Let the next live NEO telemetry retry it through the existing path.
        from grobro.ha.neo_power_runtime import clear_neo_inverter_power_read_cache
        clear_neo_inverter_power_read_cache(self)
        # Stored metadata alone does not prove recent MQTT communication.
        # NEO inverter-power switching is independent of device connectivity.
        # Fresh device traffic triggers the regular automatic refresh later.
        for device_id in tuple(self._config_cache):
            if self.__has_recent_device_activity(device_id):
                self.__refresh_config_if_needed(device_id)

    def __queue_all_config_reads(self, device_id: str, *, delay: float = 0.0) -> bool:
        """Queue the device's full config-register set using the standard read sequence."""
        known_registers = get_known_registers(device_id)
        if not self.on_config_read or not known_registers or not known_registers.config_registers:
            return False
        if self.config_reads_ready and not self.config_reads_ready():
            return False

        with self._config_read_lock:
            active = getattr(self, "_read_all_active", None)
            if active is None:
                active = set()
                self._read_all_active = active
            if device_id in active or device_id in self._config_read_inflight:
                return False

            queue = self._config_read_queues.setdefault(device_id, deque())
            if queue:
                return False

            active.add(device_id)
            for cfg in known_registers.config_registers.values():
                queue.append(cfg.growatt.register_no)

        self._config_refresh_started.add(device_id)
        try:
            self.__start_config_read_timer(
                delay, self.__kickoff_next_config_read,
                self._read_all_start_timers, device_id,
            )
        except Exception:
            with self._config_read_lock:
                self.__cancel_config_read_sequence(device_id)
            raise
        return True

    def __request_read_all(self, device_id: str, known_registers: GroBroRegisters):
        with self._config_read_lock:
            active = getattr(self, "_read_all_active", None)
            if active is None:
                active = set()
                self._read_all_active = active
            if device_id in active:
                LOG.debug(
                    "Read All already active for %s, ignoring duplicate request",
                    device_id,
                )
                return
            active.add(device_id)

        try:
            # Read each physical register once, even if several entities share it.
            read_registers: set[int] = set()
            for name, register in known_registers.holding_registers.items():
                if name.startswith("slot"):
                    try:
                        if int(name[4]) > MAX_SLOTS:
                            continue
                    except ValueError:
                        continue

                pos = register.growatt.position
                if pos.register_no in read_registers:
                    continue
                read_registers.add(pos.register_no)
                result = self.on_command(
                    make_modbus_command(
                        device_id,
                        GrowattModbusFunction.READ_SINGLE_REGISTER,
                        pos.register_no,
                    )
                )
                if not publish_succeeded(result):
                    with self._config_read_lock:
                        self.__cancel_config_read_sequence(device_id)
                    LOG.warning(
                        "%s: MQTT rejected a holding-register read; Read All can be retried",
                        _device_label(device_id),
                    )
                    return

            # Queue all config reads through the same generic path.
            with self._config_read_lock:
                self._read_all_active.discard(device_id)
            if not self.__queue_all_config_reads(device_id, delay=3.0):
                with self._config_read_lock:
                    self._read_all_active.discard(device_id)
        except Exception:
            with self._config_read_lock:
                self.__cancel_config_read_sequence(device_id)
            raise


    def __schedule_periodic_read_all(self):
        from grobro.ha.timer_runtime import daemon_timer

        try:
            interval = int(os.getenv("READ_ALL_INTERVAL", "0"))
        except ValueError:
            LOG.warning("Invalid READ_ALL_INTERVAL; periodic reads disabled")
            return
        if interval <= 0 or getattr(self, "_stopped", False):
            return
        # Keep the optional background read bounded and avoid aggressive polling.
        interval = min(86400, max(60, interval))
        if getattr(self, "_periodic_read_all_timer", None) is not None:
            return
        timer = daemon_timer(interval, self.__periodic_read_all)
        self._periodic_read_all_timer = timer
        timer.start()

    @guard_runtime
    def __periodic_read_all(self):
        self._periodic_read_all_timer = None
        try:
            if not self.config_reads_ready or not self.config_reads_ready():
                return
            for device_id in tuple(self._device_last_seen):
                if not self.__has_recent_device_activity(device_id):
                    continue
                registers = get_known_registers(device_id)
                if not registers or model.device_family.is_gateway(device_id):
                    continue
                if device_id in self._config_read_inflight or self._config_read_queues.get(device_id):
                    continue
                try:
                    self.__request_read_all(device_id, registers)
                except Exception:
                    LOG.exception("Periodic Read All failed for %s", device_id)
        finally:
            self.__schedule_periodic_read_all()

    def __start_entity_meter_reader(self):
        from grobro.ha.meter_entity import EntityMeterReader

        meter = getattr(self, "_external_meter", None)
        if meter is None or not meter.entity or getattr(self, "_entity_meter_reader", None) is not None:
            return
        reader = EntityMeterReader(meter.entity, self.__receive_entity_meter)
        self._entity_meter_reader = reader
        reader.start()

    @guard_runtime
    def __receive_entity_meter(self, reader, reading):
        if reader is getattr(self, "_entity_meter_reader", None):
            self._external_meter.receive_entity(reading)

    def __stop_entity_meter_reader(self):
        reader = getattr(self, "_entity_meter_reader", None)
        self._entity_meter_reader = None
        if reader is not None:
            reader.stop()

    def __schedule_external_meter(self):
        from grobro.ha.timer_runtime import daemon_timer

        if getattr(self, "_external_meter", None) is None or getattr(self, "_stopped", False):
            return
        if getattr(self, "_external_meter_timer", None) is not None:
            return
        timer = daemon_timer(1, self.__external_meter_tick)
        self._external_meter_timer = timer
        timer.start()

    @guard_runtime
    def __external_meter_tick(self):
        self._external_meter_timer = None
        try:
            meter = self._external_meter
            source_ready = bool(self.config_reads_ready and self.config_reads_ready() and self.on_command)
            live = self.__has_recent_device_activity(meter.device)
            if not getattr(self, "_ha_mqtt_connected", False) or not live:
                meter.invalidate()
            controller = getattr(self, "_load_first", None)
            if controller is None or not self._load_first_enabled:
                meter.tick(self.on_command, ready=source_ready and live)
            else:
                if meter.active:
                    from grobro.ha.meter_protocol import make_meter_reading_command
                    if not source_ready or not live or not publish_succeeded(
                            self.on_command(make_meter_reading_command(meter.device, None))):
                        return
                    meter.active = False
                ready = source_ready and live and getattr(self, "_ha_mqtt_connected", False)
                now = time.monotonic()
                controller.tick(meter.watts, meter.received, now,
                                self.__write_load_first_power, ready=ready)
        except Exception:
            LOG.exception("External meter update failed")
        finally:
            self.__schedule_external_meter()

    def __write_load_first_power(self, target):
        device = self._external_meter.device
        result = self.on_command(make_modbus_command(
            device, GrowattModbusFunction.PRESET_SINGLE_REGISTER, 257, target))
        if not publish_succeeded(result):
            return False
        try:
            self.on_command(make_modbus_command(
                device, GrowattModbusFunction.READ_SINGLE_REGISTER, 257))
        except Exception:
            LOG.exception("Load First power readback request failed")
        return True

    def __stop_external_meter(self):
        timer = getattr(self, "_external_meter_timer", None)
        if timer is not None:
            timer.cancel()
            self._external_meter_timer = None
        meter = getattr(self, "_external_meter", None)
        if meter is not None:
            meter.invalidate()
            controller = getattr(self, "_load_first", None)
            if controller is not None:
                controller.reset()
                if self._load_first_enabled and not meter.active:
                    return
            try:
                ready = bool(self.on_command and self.config_reads_ready and self.config_reads_ready()
                             and self.__has_recent_device_activity(meter.device))
                meter.tick(self.on_command, ready=ready)
            except Exception:
                LOG.exception("Could not withdraw external meter reading")

    def __reset_config_read_state(self) -> None:
        """Cancel an interrupted Read All/config-read cycle.

        MQTT/HA restarts can interrupt a sequence after _read_all_active was set.
        Clearing the transient queue/inflight state on reconnect prevents the
        next Read All press from being treated as a duplicate forever.
        """
        with self._config_read_lock:
            for timer in getattr(self, "_read_all_start_timers", {}).values():
                timer.cancel()
            getattr(self, "_read_all_start_timers", {}).clear()
            for timer in list(self._config_read_timers.values()):
                try:
                    timer.cancel()
                except Exception:  # pragma: no cover
                    pass
            self._config_read_timers.clear()
            self._config_read_queues.clear()
            self._config_read_inflight.clear()
            getattr(self, "_read_all_active", set()).clear()
            self._config_refresh_started.clear()

    @guard_runtime
    def __recover_after_home_assistant_restart(self, client) -> None:
        """Restore command handling after HA Core restarts while MQTT stays up."""
        self.__reset_config_read_state()

        if client is not None:
            self.__subscribe_commands(client)

        # Force the next live telemetry/config packet to rebuild discovery and
        # publish fresh state instead of being suppressed by pre-restart caches.
        from grobro.ha.cleanup import clear_reconnect_caches
        clear_reconnect_caches(self)

        # Retained availability from an earlier HA/process session must not keep
        # stale values looking current. Fresh device traffic sets them online.
        self.__publish_offline_devices()

        # Refresh all config registers for every known device through the
        # same generic queue used by Read All. This includes Wi-Fi RSSI (R76)
        # without introducing any device-family-specific request.
        for known_device_id in tuple(self._config_cache):
            if self.__has_recent_device_activity(known_device_id):
                self.__refresh_config_if_needed(known_device_id)

        from grobro.ha.neo_power_runtime import schedule_known_neo_state_probe
        schedule_known_neo_state_probe(self, delay=0.5)
        if getattr(self, "_load_first", None) is not None:
            self.__publish_load_first_switch()

    def __publish_load_first_switch(self):
        controller = self._load_first
        device = self._external_meter.device
        for component, key, name, value, extra in (
            ("switch", "load_first_enabled", "Load First Regulation", self._load_first_enabled,
             {"payload_on": "ON", "payload_off": "OFF", "icon": "mdi:home-lightning-bolt"}),
            ("switch", "load_first_only_pv", "Load First Only PV", controller.only_pv,
             {"payload_on": "ON", "payload_off": "OFF", "icon": "mdi:solar-power"}),
            ("number", "load_first_interval", "Load First Interval", controller.interval,
             {"min": 5, "max": 20, "step": 1, "unit_of_measurement": "s", "mode": "box", "icon": "mdi:timer-outline"}),
        ):
            base = f"{HA_BASE_TOPIC}/{component}/grobro/{device}/{key}"
            discovery = {
                "name": name, "unique_id": f"grobro_{device}_{key}",
                "command_topic": f"{base}/set", "state_topic": f"{base}/get",
                "availability_topic": self._bridge_topic(), **extra,
            }
            self._client.publish(f"{HA_BASE_TOPIC}/{component}/grobro_{device}_{key}/config",
                                 json.dumps(discovery), retain=True)
            state = ("ON" if value else "OFF") if component == "switch" else str(value)
            self._client.publish(f"{base}/get", state, retain=True)

    def __set_load_first_setting(self, key, value):
        if self._load_first_settings_pending:
            self.__publish_load_first_switch()
            return
        from threading import Thread
        from grobro.ha.supervisor_config import save_addon_options
        self._load_first_settings_pending = True
        controller = self._load_first

        def persist():
            success = False
            try:
                save_addon_options({key: value})
                success = True
            except Exception:
                LOG.exception("Could not save Load First setting")
            finally:
                with runtime_lock(self):
                    self._load_first_settings_pending = False
                    if not getattr(self, "_stopped", False) and self._load_first is controller:
                        if success:
                            if key == "METER_LOAD_FIRST":
                                self._load_first_enabled = value
                                controller.last_check = None
                                controller.last_grid = None
                            elif key == "METER_ONLY_PV":
                                controller.only_pv = value
                            elif key == "METER_INTERVAL":
                                controller.interval = value
                        self.__publish_load_first_switch()

        try:
            Thread(target=persist, name="grobro-load-first-settings", daemon=True).start()
        except (RuntimeError, OSError):
            self._load_first_settings_pending = False
            raise

    def __subscribe_commands(self, client):
        was_pending = getattr(self, "_command_subscription_pending", False)
        self._command_subscription_pending = True
        try:
            subscriptions = _command_subscriptions()
            meter = getattr(self, "_external_meter", None)
            if meter is not None and meter.topic:
                subscriptions = [*subscriptions, (meter.topic, 0)]
            result = client.subscribe(subscriptions)
        except Exception:
            if not was_pending:
                LOG.exception("Could not subscribe to HA commands; will retry on device activity")
            return
        self._command_subscription_pending = not publish_succeeded(result)
        if self._command_subscription_pending and not was_pending:
            LOG.warning("MQTT rejected HA command subscription; will retry on device activity")

    @guard_runtime
    def __on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if subscription_rejected(reason_codes):
            # Local acceptance of subscribe() does not mean the broker granted
            # it. Retry from the existing device-activity recovery path.
            self._command_subscription_pending = True
            if not getattr(self, "_subscription_failure_logged", False):
                LOG.error("Home Assistant MQTT broker rejected a subscription; check broker permissions")
            self._subscription_failure_logged = True
        else:
            # Broker granted this subscription; local acceptance alone is
            # not sufficient evidence of that outcome.
            self._command_subscription_pending = False
            self._subscription_failure_logged = False

    def __on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        """Do not show devices online while the HA MQTT transport is down."""
        with runtime_lock(self):
            if getattr(self, "_stopped", False):
                return
            from grobro.ha.device_inventory import mark_all_devices_offline
            mark_all_devices_offline()
            # Reconnection will clear and rebuild publication caches.
            self._bridge_online_pending = True
            self._ha_mqtt_connected = False
            meter = getattr(self, "_external_meter", None)
            if meter is not None:
                meter.invalidate()
            controller = getattr(self, "_load_first", None)
            if controller is not None:
                controller.reset()
        LOG.warning("Home Assistant MQTT disconnected; device states will recover on reconnect")

    def __on_connect_fail(self, client, userdata):
        if self._stopped or getattr(self, "_connection_failure_logged", False):
            return
        self._connection_failure_logged = True
        LOG.error("Home Assistant MQTT connection failed; automatic reconnection remains active")

    def __on_connect(self, client, userdata, flags, reason_code, properties):
        LOG.debug("Connected to HA MQTT server with result code %s", reason_code)
        with runtime_lock(self):
            if getattr(self, "_stopped", False):
                return
            if getattr(reason_code, "is_failure", False):
                # A rejected reconnect must never preserve a previous connected
                # state or let queued publishes mark devices online.
                self._ha_mqtt_connected = False
                self._bridge_online_pending = True
                from grobro.ha.device_inventory import mark_all_devices_offline
                mark_all_devices_offline()
                self.__on_connect_fail(client, userdata)
                return
            self._connection_failure_logged = False
            self._ha_mqtt_connected = True
            self.__publish_bridge_online()
            self.__recover_after_home_assistant_restart(client)
        LOG.info(
            "Connected to Home Assistant; controls and device states are ready"
        )

    def __on_message(self, client, userdata, msg: mqtt.MQTTMessage):
        with runtime_lock(self):
            if getattr(self, "_stopped", False):
                return
            try:
                self.__handle_message(client, userdata, msg)
            except (UnicodeError, ValueError, TypeError, KeyError, OverflowError) as exc:
                LOG.warning("Invalid Home Assistant command on %s (%s)", msg.topic, type(exc).__name__)
            except Exception:
                LOG.exception("Home Assistant command failed on %s", msg.topic)

    def __handle_message(self, client, userdata, msg: mqtt.MQTTMessage):
        meter = getattr(self, "_external_meter", None)
        if meter is not None and meter.topic and msg.topic == meter.topic:
            meter.receive(msg.payload, retained=bool(getattr(msg, "retain", False)), now=time.monotonic())
            return
        # A normal HA Core restart often leaves Mosquitto running, so Paho never
        # reconnects and __on_connect is not called. Home Assistant publishes its
        # MQTT birth message on <discovery-prefix>/status instead. Treat that
        # "online" message as an explicit command/discovery recovery trigger.
        if msg.topic == f"{HA_BASE_TOPIC}/status":
            payload = msg.payload.decode(errors="ignore").strip().lower()
            if payload == "online":
                self.__recover_after_home_assistant_restart(client)
                LOG.info(
                    "Home Assistant restarted; Better GroBro controls were restored"
                )
            return

        parts = msg.topic.removeprefix(f"{HA_BASE_TOPIC}/").split("/")
        if len(parts) != 5 or parts[0] not in {"number", "time", "button", "switch", "select", "config"}:
            return
        cmd_type, _, device_id, cmd_name, action = parts
        settings = {
            ("switch", "load_first_enabled"): "METER_LOAD_FIRST",
            ("switch", "load_first_only_pv"): "METER_ONLY_PV",
            ("number", "load_first_interval"): "METER_INTERVAL",
        }
        setting = settings.get((cmd_type, cmd_name))
        if setting:
            controller = getattr(self, "_load_first", None)
            if (controller is not None and device_id == self._external_meter.device
                    and action == "set" and not getattr(msg, "retain", False)):
                raw = msg.payload.decode().strip().upper()
                if cmd_type == "switch":
                    if raw not in ("ON", "OFF"):
                        raise ValueError("invalid Load First switch state")
                    value = raw == "ON"
                else:
                    value = int(raw)
                    if not 5 <= value <= 20:
                        raise ValueError("invalid Load First interval")
                self.__set_load_first_setting(setting, value)
            return

        LOG.debug("Received %s %s command %s for device %s", cmd_type, action, cmd_name, device_id)

        known_registers = get_known_registers(device_id)
        if not known_registers:
            LOG.info("Ignoring command for unrecognized Growatt device %s", device_id)
            return

        # Buttons
        if cmd_type == "button":
            if cmd_name == "read_all":
                self.__request_read_all(device_id, known_registers)
                return

            if action == "read":
                reg = known_registers.holding_registers.get(cmd_name)
                if not reg:
                    LOG.error(
                        "Home Assistant requested an unsupported read action \"%s\" for %s",
                        cmd_name,
                        _device_label(device_id),
                    )
                    return

                pos = reg.growatt.position

                self.on_command(
                    make_modbus_command(
                        device_id,
                        GrowattModbusFunction.READ_SINGLE_REGISTER,
                        pos.register_no,
                    )
                )

                return
                
        # Number / Switch / Time / Select
        if cmd_type in {"number", "switch", "time", "select"} and action == "set":
            raw_value = msg.payload.decode().strip()

            reg = known_registers.holding_registers.get(cmd_name)
            if not reg:
                LOG.error(
                    "Home Assistant requested an unsupported setting \"%s\" for %s",
                    cmd_name,
                    _device_label(device_id),
                )
                return

            if cmd_type == "switch":
                if raw_value.upper() not in {"ON", "OFF"}:
                    raise ValueError("invalid switch state")
                parsed_value = 1 if raw_value.upper() == "ON" else 0

            elif cmd_type == "time":
                hour, minute = map(int, raw_value.split(":")[:2])
                if not (0 <= hour <= 23 and 0 <= minute <= 59):
                    raise ValueError("invalid time")
                parsed_value = (hour * 256) + minute

            elif cmd_type == "select":
                options = getattr(
                    reg.homeassistant,
                    "options",
                    None,
                )

                if options:
                    reverse_options = {
                        value: int(key)
                        for key, value in options.items()
                    }

                    if raw_value not in reverse_options:
                        LOG.error(
                            "Home Assistant sent unsupported value \"%s\" for setting \"%s\"",
                            raw_value,
                            cmd_name,
                        )
                        return

                    parsed_value = reverse_options[raw_value]

                else:
                    parsed_value = int(raw_value)

            else:
                parsed_value = int(raw_value)

            pos = reg.growatt.position

            LOG.debug(
                "Setting %s register %s to value %s",
                cmd_name,
                pos.register_no,
                parsed_value,
            )

            write_result = self.on_command(
                make_modbus_command(
                    device_id,
                    GrowattModbusFunction.PRESET_SINGLE_REGISTER,
                    pos.register_no,
                    parsed_value,
                )
            )

            if not publish_succeeded(write_result):
                LOG.warning(
                    "%s: MQTT rejected the write for %s; skipping readback",
                    _device_label(device_id),
                    cmd_name,
                )
                return

            if cmd_type == "select":
                LOG.info(
                    "SELECT TRACE command %s/%s register=%s requested=%r encoded=%s write_mqtt_accepted",
                    _device_label(device_id), cmd_name, pos.register_no,
                    raw_value, parsed_value,
                )

            LOG.debug(
                "Triggering read-after-write for Command %s register %s",
                cmd_name,
                pos.register_no,
            )

            try:
                self.on_command(
                    make_modbus_command(
                        device_id,
                        GrowattModbusFunction.READ_SINGLE_REGISTER,
                        pos.register_no,
                    )
                )
            except Exception:
                LOG.exception("Could not request readback for %s setting %s", device_id, cmd_name)

            # Some NEO firmware does not reliably answer a standalone read of
            # holding register 0. Mirror the accepted user command as retained
            # switch state; a later real readback still replaces it.
            if (
                cmd_type == "switch"
                and cmd_name == "inverter_power"
                and model.is_family(device_id, "neo")
                and raw_value.upper() in {"ON", "OFF"}
                and publish_succeeded(write_result)
            ):
                from grobro.ha.neo_power_runtime import _publish_retained_switch_state
                _publish_retained_switch_state(self, device_id, raw_value.upper())

            return

        # Config
        if cmd_type == "config" and action == "set":
            register_no = int(cmd_name)
            raw_value = msg.payload.decode().strip()

            # Special case: Sync Time (register 31)
            if register_no == 31:
                from datetime import datetime
                value = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # Normal config registers: use numeric or string value as-is
            else:
                value = raw_value

            if self.on_config_command:
                self.on_config_command(device_id, register_no, value)
            return

    # ------------------- Internals -------------------

    def __refresh_device_activity(self, device_id: str):
        """Record live traffic even when its availability publish fails."""
        from grobro.ha.device_inventory import observe_device_activity
        observe_device_activity(device_id)
        if getattr(self, "_command_subscription_pending", False):
            self.__subscribe_commands(self._client)
        try:
            self.__publish_availability(device_id, True)
        except Exception:
            LOG.exception("Could not publish online availability for %s; will retry on device activity", device_id)
        if DEVICE_TIMEOUT > 0:
            self.__reset_device_timer(device_id)

    @guard_runtime
    def __reset_device_timer(self, device_id: str):
        if getattr(self, "_stopped", False):
            return
        from grobro.ha.timer_runtime import daemon_timer, effective_device_timeout

        now = time.monotonic()
        lock = self._device_timer_lock

        def arm_timeout(delay: float, d_id: str):
            def run(current_device: str):
                with runtime_lock(self):
                    if self._device_timers.get(current_device) is timer:
                        check_timeout(current_device)

            self._device_timers.pop(d_id, None)
            try:
                timer = daemon_timer(delay, run, args=(d_id,))
                self._device_timers[d_id] = timer
                timer.start()
            except (RuntimeError, OSError) as exc:
                self._device_timers.pop(d_id, None)
                LOG.warning("Could not schedule device timeout for %s (%s)", d_id, exc)

        def check_timeout(d_id: str):
            with runtime_lock(self):
                with lock:
                    if getattr(self, "_stopped", False):
                        return
                    last_seen = self._device_last_seen.get(d_id)
                    if last_seen is None:
                        self._device_timers.pop(d_id, None)
                        return

                    timeout = effective_device_timeout(self, d_id)
                    remaining = timeout - (time.monotonic() - last_seen)
                    if remaining > 0:
                        arm_timeout(remaining, d_id)
                        return

                    self._device_timers.pop(d_id, None)
                    self._device_last_seen.pop(d_id, None)

                LOG.warning(
                    "%s has stopped sending data; Home Assistant values are now unavailable",
                    _device_label(d_id),
                )
                self.__publish_availability(d_id, False)

        with lock:
            self._device_last_seen[device_id] = now
            timer = self._device_timers.get(device_id)
            if timer is not None and timer.is_alive():
                return

            arm_timeout(effective_device_timeout(self, device_id), device_id)

    def __publish_availability(self, device_id: str, online: bool):
        # Paho can accept an outgoing publish into a local queue while offline.
        # Never turn a device card green until the broker reconnects.
        if not getattr(self, "_ha_mqtt_connected", False):
            return False
        if online and getattr(self, "_bridge_online_pending", False):
            # Do not publish a device as online before bridge availability
            # has been accepted by the MQTT client.
            if not self.__publish_bridge_online():
                return False

        availability = self._last_availability
        primary_changed = availability.get(device_id) is not online
        if primary_changed:
            LOG.debug("Set device %s availability: %s", device_id, online)
            result = self._client.publish(
                f"{HA_BASE_TOPIC}/grobro/{device_id}/availability",
                "online" if online else "offline",
                retain=True,
            )
            if not publish_succeeded(result):
                return False

            # Track the primary device availability independently of the optional
            # online entity. Do not republish it when only that entity needs retry.
            availability[device_id] = online
            if not online:
                # The first live packet after an offline period must be
                # published even when its values equal the old cached state.
                from grobro.ha.performance import clear_device_publish_cache
                clear_device_publish_cache(self, device_id)
            from grobro.ha.device_inventory import observe_device_availability
            observe_device_availability(device_id, online)
            if not online and model.is_family(device_id, "neo"):
                # Present the NEO inverter control as OFF, not unavailable.
                # This only publishes a retained HA state; it never sends
                # an inverter command to the physical device.
                from grobro.ha.neo_power_runtime import _publish_retained_switch_state
                _publish_retained_switch_state(self, device_id, "OFF")

        if AVAILABILITY_SENSOR:
            optional_cache = getattr(self, "_last_online_sensor", None)
            if optional_cache is None:
                optional_cache = self._last_online_sensor = {}
            if optional_cache.get(device_id) is not online:
                result = self._client.publish(
                    f"{HA_BASE_TOPIC}/grobro/{device_id}/online",
                    "ON" if online else "OFF",
                    retain=True,
                )
                if publish_succeeded(result):
                    optional_cache[device_id] = online
        return primary_changed

    def __detect_neo_pv_count(self, device_id: str, payload: dict) -> None:
        if not model.uses_dynamic_pv_count(device_id):
            return
        if self._neo_pv_count.get(device_id) == 4:
            return

        pv = payload.get("Ppv", 0) or 0
        p1 = payload.get("Ppv1", 0) or 0
        p2 = payload.get("Ppv2", 0) or 0
        p3 = payload.get("Ppv3", 0) or 0
        p4 = payload.get("Ppv4", 0) or 0

        if pv > 0:
            if abs(pv - (p1 + p2 + p3 + p4)) < 10 and (p3 > 0 or p4 > 0):
                LOG.info(
                    "%s: detected four PV inputs",
                    _device_label(device_id),
                )
                self._neo_pv_count[device_id] = 4
                return
            if abs(pv - (p1 + p2)) < 10:
                self._neo_pv_count[device_id] = 2
                return

    def __publish_device_discovery(self, device_id: str, effective_max_bat: int | None = None):
        known_registers = get_known_registers(device_id)
        if not known_registers:
            LOG.info(
                "Home Assistant setup skipped for unrecognized Growatt device %s",
                device_id,
            )
            return
        if effective_max_bat is None:
            # Configuration can arrive before the first live measurement after
            # a restart. Restore previously confirmed battery slots before
            # building discovery, otherwise HA deletes Bat2/Bat3 entities.
            if not isinstance(MAX_BAT, int) and device_id not in _MAX_BAT_CACHE:
                from grobro.ha.sensor_cache import saved_max_bat
                _MAX_BAT_CACHE[device_id] = saved_max_bat(self, device_id)
            effective_max_bat = _resolve_max_bat(device_id)

        signature = (
            effective_max_bat,
            self._neo_pv_count.get(device_id),
            runtime_language(),
        )
        # Retry incomplete legacy migration even if the current device-level
        # discovery was already accepted in a previous packet.
        self.__migrate_entity_discovery(device_id, known_registers)
        if (
            device_id in self._discovery_cache
            and self._discovery_signature.get(device_id) == signature
        ):
            return

        topic = f"{HA_BASE_TOPIC}/device/{device_id}/config"

        payload = build_discovery_payload(
            device_id, known_registers, self.__device_info_from_config(device_id),
            base_topic=HA_BASE_TOPIC, bridge_topic=self._bridge_topic(),
            effective_max_bat=effective_max_bat, pv_count=self._neo_pv_count.get(device_id),
            max_slots=MAX_SLOTS, device_timeout=DEVICE_TIMEOUT,
            availability_sensor=AVAILABILITY_SENSOR,
        )

        payload_str = json.dumps(payload, sort_keys=True, separators=(",", ":"))

        if self._discovery_payload_cache.get(device_id) == payload_str:
            LOG.debug("Discovery unchanged for %s, skipping", device_id)
            if device_id not in self._discovery_cache:
                self._discovery_cache.append(device_id)
            if self.__publish_discovery_metadata(device_id, include_sw_version=True):
                self._discovery_signature[device_id] = signature
            return

        LOG.info(
            "Home Assistant: updating entities for %s",
            _device_label(device_id),
        )
        # Updating a retained device discovery payload is sufficient. Sending
        # an empty payload first removes every component from the HA registry,
        # breaking existing dashboards even if immediately republished.
        result = self._publish_discovery_message(topic, payload_str, retain=True)
        if not publish_succeeded(result):
            return
        self._discovery_payload_cache[device_id] = payload_str
        if device_id not in self._discovery_cache:
            self._discovery_cache.append(device_id)

        if self.__publish_discovery_metadata(device_id):
            self._discovery_signature[device_id] = signature

    def __publish_discovery_metadata(self, device_id: str, *, include_sw_version=False) -> bool:
        metadata = [("serial", device_id), ("type", get_device_type_name(device_id))]
        if include_sw_version:
            metadata.append(("sw_version", device_id))
        succeeded = True
        for name, value in metadata:
            result = self._publish_discovery_message(
                f"{HA_BASE_TOPIC}/grobro/{device_id}/{name}", value, retain=True,
            )
            succeeded = publish_succeeded(result) and succeeded
        return succeeded

    def __migrate_entity_discovery(self, device_id: str, known_registers: GroBroRegisters):
        if device_id in self._migration_done:
            return

        migration_payload = json.dumps({"migrate_discovery": True})
        results = []
        old_entities = [("set_wirk", "number")]
        for e_name, e_type in old_entities:
            results.append(self._publish_discovery_message(
                f"{HA_BASE_TOPIC}/{e_type}/grobro/{device_id}_{e_name}/config",
                migration_payload,
                retain=True,
            ))
        for cmd_name, cmd in known_registers.holding_registers.items():
            cmd_type = cmd.homeassistant.type
            results.append(self._publish_discovery_message(
                f"{HA_BASE_TOPIC}/{cmd_type}/grobro/{device_id}_{cmd_name}/config",
                migration_payload,
                retain=True,
            ))
            results.append(self._publish_discovery_message(
                f"{HA_BASE_TOPIC}/{cmd_type}/grobro/{device_id}_{cmd_name}_read/config",
                migration_payload,
                retain=True,
            ))
        for state_name in known_registers.input_registers:
            results.append(self._publish_discovery_message(
                f"{HA_BASE_TOPIC}/sensor/grobro/{device_id}_{state_name}/config",
                migration_payload,
                retain=True,
            ))

        if all(publish_succeeded(result) for result in results):
            self._migration_done.add(device_id)

    def __device_info_from_config(self, device_id: str):
        # Find matching config
        config = self._config_cache.get(device_id)
        config_path = f"config_{device_id}.json"

        # Fallback: try loading from file
        if not config:
            config = model.DeviceConfig.from_file(config_path)
            self._config_cache[device_id] = config
            LOG.info(
                "%s: restored saved device information",
                _device_label(device_id),
            )

        # Fallback 2: save minimal config if it was neither in cache nor on disk
        if not config:
            config = model.DeviceConfig(serial_number=device_id)
            from grobro.ha.config_runtime import persist_device_config
            persist_device_config(self, device_id, config)
            self._config_cache[device_id] = config
            LOG.info(
                "%s: created initial device information",
                _device_label(device_id),
            )

        # Device Info for HA
        device_info: dict = {
            "identifiers": [device_id],
            "name": f"Growatt {device_id}",
            "manufacturer": "Growatt",
            "serial_number": device_id,
        }

        type_name = get_device_type_name(device_id)

        known_model_id = {
            "55": "NEO-series",
            "72": "NEXA-series",
            "61": "NOAH-series",
        }.get(getattr(config, "device_type", None))

        if known_model_id:
            device_info["model"] = known_model_id
        else:
            device_info["model"] = f"{type_name}-series"

        if getattr(config, "model_id", None):
            device_info["model"] += f" ({config.model_id})"
        if getattr(config, "sw_version", None):
            device_info["sw_version"] = config.sw_version
        if getattr(config, "hw_version", None):
            device_info["hw_version"] = config.hw_version
        if getattr(config, "mac_address", None):
            mac = _normalize_mac_address(config.mac_address)
            if mac:
                device_info["connections"] = [["mac", mac]]

        return device_info

    def __start_config_read_timer(self, delay, callback, timers, device_id, *args):
        """Run only if this timer still belongs to the current read sequence."""
        def run():
            with runtime_lock(self):
                if timers.get(device_id) is timer:
                    callback(device_id, *args)

        timer = Timer(delay, run)
        timer.daemon = True
        timers[device_id] = timer
        timer.start()

    def __cancel_config_read_sequence(self, device_id: str):
        """Release failed reads; caller must hold _config_read_lock."""
        self._config_read_inflight.pop(device_id, None)
        self._config_read_queues.pop(device_id, None)
        for timers in (self._config_read_timers, getattr(self, "_read_all_start_timers", {})):
            timer = timers.pop(device_id, None)
            if timer is not None:
                timer.cancel()
        getattr(self, "_read_all_active", set()).discard(device_id)
        self._config_refresh_started.discard(device_id)

    @guard_runtime
    def __kickoff_next_config_read(self, device_id: str):
        if self.config_reads_ready and not self.config_reads_ready():
            with self._config_read_lock:
                self.__cancel_config_read_sequence(device_id)
            return
        with self._config_read_lock:
            timer = getattr(self, "_read_all_start_timers", {}).pop(device_id, None)
            if timer is not None:
                timer.cancel()
            # already waiting for a response
            if device_id in self._config_read_inflight:
                return

            q = self._config_read_queues.get(device_id)
            if not q:
                self._config_read_queues.pop(device_id, None)
                getattr(self, "_read_all_active", set()).discard(device_id)
                return

            register_no = q.popleft()
            self._config_read_inflight[device_id] = register_no

            # Arm before sending: a fast/synchronous response may already start
            # the next read and must not have its timer overwritten afterward.
            try:
                # Wi-Fi RSSI is optional telemetry on all device families.
                # A missing standalone R76 response must not block the common
                # config queue for a full minute, regardless of device family.
                read_timeout = 10 if register_no == 76 else 60
                self.__start_config_read_timer(
                    read_timeout, self.__config_read_timeout,
                    self._config_read_timers, device_id, register_no,
                )
            except Exception:
                self.__cancel_config_read_sequence(device_id)
                raise

        if self.on_config_read:
            try:
                result = self.on_config_read(device_id, register_no)
                if not publish_succeeded(result):
                    with self._config_read_lock:
                        self.__cancel_config_read_sequence(device_id)
                    LOG.warning("%s: MQTT rejected the config read; Read All can be retried", _device_label(device_id))
            except Exception:
                with self._config_read_lock:
                    self.__cancel_config_read_sequence(device_id)
                raise

    @guard_runtime
    def __config_read_timeout(self, device_id: str, register_no: int):
        with self._config_read_lock:
            inflight = self._config_read_inflight.get(device_id)
            if inflight != register_no:
                return

            if register_no == 76:
                LOG.info(
                    "%s: no direct reply to Wi-Fi Signal Strength (register 76) within 10 seconds; "
                    "a separately received or retained Wi-Fi value may still be displayed",
                    _device_label(device_id),
                )
            else:
                LOG.info(
                    "%s: no direct reply to %s before timeout; continuing with next setting",
                    _device_label(device_id),
                    _config_register_label(device_id, register_no),
                )

            self._config_read_inflight.pop(device_id, None)
            self._config_read_timers.pop(device_id, None)

        # continue with next queued register
        self.__kickoff_next_config_read(device_id)

    @guard_runtime
    def handle_config_read_response(self, device_id: str, register_no: int):
        # A successful config read is a direct response from the device and must
        # refresh its availability even if regular telemetry is infrequent.
        self.__refresh_device_activity(device_id)
        with self._config_read_lock:
            inflight = self._config_read_inflight.get(device_id)
            if inflight != register_no:
                return

            LOG.debug(
                "Config read completed for %s register=%s",
                device_id,
                register_no,
            )

            timer = self._config_read_timers.pop(device_id, None)
            if timer:
                timer.cancel()

            self._config_read_inflight.pop(device_id, None)

        # continue with next queued read
        self.__kickoff_next_config_read(device_id)
