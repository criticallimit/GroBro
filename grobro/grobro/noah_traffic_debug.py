"""Passive full MQTT traffic capture for NOAH devices.

The capture records traffic already passing through GroBro. It does not create
additional MQTT traffic, Modbus reads or device writes. The resulting JSONL may
contain sensitive configuration payloads and is intended only for diagnostics.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
from datetime import datetime, timezone

from grobro.grobro.noah_protocol_debug import decode_interesting_noah_packet
from grobro.model.device_family import uses_noah_protocol

LOG = logging.getLogger(__name__)

REGISTER_DEBUG = os.getenv("REGISTER_DEBUG", "false").lower() == "true"
REGISTER_DEBUG_DIR = os.getenv("REGISTER_DEBUG_DIR", "/share/GroBro/register_debug")

from grobro.grobro.diagnostic_io import append_lines


def _message_types(data: bytes | None) -> tuple[int | None, int | None]:
    if not data or len(data) < 8:
        return None, None
    try:
        return (
            struct.unpack_from(">H", data, 4)[0],
            struct.unpack_from(">H", data, 6)[0],
        )
    except struct.error:
        return None, None


def capture_noah_mqtt_traffic(
    *,
    device_id: str,
    direction: str,
    topic: str,
    payload: bytes,
    decoded: bytes | None = None,
    qos: int | None = None,
    retain: bool | None = None,
    forwarded_for: str | None = None,
    publish_rc: int | None = None,
    publish_mid: int | None = None,
) -> None:
    """Append one exact NOAH MQTT packet to the passive traffic log."""
    if not REGISTER_DEBUG or not uses_noah_protocol(str(device_id)):
        return

    try:
        raw = bytes(payload)
        clear = bytes(decoded) if decoded is not None else None
        raw_type4, raw_type6 = _message_types(raw)
        clear_type4, clear_type6 = _message_types(clear)
        interpretation = decode_interesting_noah_packet(clear)
        record = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "device_id": device_id,
            "direction": direction,
            "topic": str(topic),
            "qos": qos,
            "retain": retain,
            "forwarded_for": forwarded_for,
            "payload_len": len(raw),
            "payload_b64": base64.b64encode(raw).decode("ascii"),
            "raw_msg_type_offset4": raw_type4,
            "raw_msg_type_offset6": raw_type6,
            "decoded_len": len(clear) if clear is not None else None,
            "decoded_b64": (
                base64.b64encode(clear).decode("ascii")
                if clear is not None
                else None
            ),
            "decoded_msg_type_offset4": clear_type4,
            "decoded_msg_type_offset6": clear_type6,
            "decoded_interpretation": interpretation,
        }
        if direction == "grobro_to_cloud":
            record["publish_rc"] = publish_rc
            record["publish_mid"] = publish_mid
            record["publish_status"] = (
                "accepted_by_client" if publish_rc == 0 else
                "rejected_by_client" if publish_rc is not None else "unknown"
            )
        path = os.path.join(REGISTER_DEBUG_DIR, "noah_mqtt_traffic.jsonl")
        append_lines(path, json.dumps(record, separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError, struct.error) as exc:
        LOG.warning("NOAH MQTT traffic capture failed: %s", exc)

def install_noah_traffic_debug_hook() -> None:
    """Backward-compatible no-op; traffic capture runs directly in Client."""
    return None
