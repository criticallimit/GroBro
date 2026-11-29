"""External meter runtime, called under the HA client's runtime lock."""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

from grobro.ha.meter_protocol import make_meter_reading_command, parse_meter_payload
from grobro.model.device_family import uses_noah_protocol
from grobro.model.mqtt_config import publish_succeeded

LOG = logging.getLogger(__name__)


@dataclass
class ExternalMeter:
    topic: str
    device: str
    json_path: str = ""
    invert: bool = False
    watts: int | None = None
    received: float = 0.0
    sent: float | None = None
    pending: bool = False
    active: bool = False
    entity: str = ""
    entity_reported_at: float | None = None

    @classmethod
    def from_env(cls):
        topic = os.getenv("METER_TOPIC", "").strip()
        device = os.getenv("METER_DEVICE", "").strip()
        entity = os.getenv("METER_ENTITY", "").strip()
        if entity:
            from grobro.ha.meter_entity import valid_power_entity_id
            if not valid_power_entity_id(entity) or not uses_noah_protocol(device):
                LOG.warning("External meter disabled: configure a power sensor and a NOAH/NEXA serial")
                return None
            return cls("", device, invert=os.getenv("METER_INVERT", "").lower() == "true", entity=entity)
        if not topic and not device:
            return None
        ha_base = os.getenv("HA_BASE_TOPIC", "homeassistant")
        reserved = topic == f"{ha_base}/status" or (topic.startswith(f"{ha_base}/") and topic.endswith(("/set", "/read")))
        if not topic or reserved or any(c in topic for c in ("#", "+", "\x00")) or not uses_noah_protocol(device):
            LOG.warning("External meter disabled: configure an exact topic and a NOAH/NEXA serial")
            return None
        return cls(topic, device, os.getenv("METER_JSON_PATH", ""), os.getenv("METER_INVERT", "").lower() == "true")

    def receive(self, payload: bytes, *, retained: bool, now: float):
        if retained:
            return
        value = parse_meter_payload(payload, self.json_path)
        if value is None:
            self.invalidate()
            return
        self.watts = round(-value if self.invert else value)
        self.received = now
        self.pending = True

    def receive_entity(self, reading):
        if reading is None:
            self.invalidate()
            return
        if self.entity_reported_at is not None and reading.reported_at <= self.entity_reported_at:
            return
        self.entity_reported_at = reading.reported_at
        self.watts = round(-reading.watts if self.invert else reading.watts)
        self.received = reading.received
        self.pending = True

    def invalidate(self):
        self.watts = None
        self.pending = False

    def tick(self, send, *, ready: bool, now: float | None = None):
        now = time.monotonic() if now is None else now
        if not ready:
            self.invalidate()
            return
        if self.watts is None or now - self.received >= 60 or now < self.received:
            self.invalidate()
            if self.active and publish_succeeded(send(make_meter_reading_command(self.device, None))):
                self.active = False
                self.sent = now
            return
        elapsed = float("inf") if self.sent is None else now - self.sent
        if elapsed < 2 or (not self.pending and elapsed < 30):
            return
        if publish_succeeded(send(make_meter_reading_command(self.device, self.watts))):
            self.active = True
            self.pending = False
            self.sent = now
