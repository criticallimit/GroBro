"""Conservative retained-topic ownership preview for a retired HA broker.

No MQTT client, deletion or publication is performed here. Only exact topics
with proven discovery origin and matching registered device identifiers enter
the preview. Unknown or legacy topics are left untouched.
"""
import json

FORK_ORIGIN = "https://github.com/criticallimit/GroBro"


def _owned_discovery(payload, serial):
    try:
        data = json.loads(payload)
    except (ValueError, TypeError, UnicodeError):
        return False
    if not isinstance(data, dict):
        return False
    origin = data.get("o")
    components = data.get("cmps")
    if not isinstance(origin, dict) or origin.get("url") != FORK_ORIGIN:
        return False
    if not isinstance(components, dict) or not components:
        return False
    prefix = f"grobro_{serial}_"
    return all(
        isinstance(key, str) and key.startswith(prefix)
        and isinstance(component, dict) and component.get("unique_id") == key
        for key, component in components.items()
    )


def preview_owned_topics(retained, *, base_topic, known_serials, published_topics=()):
    """Return exact topics only, without including their potentially private values.

    published_topics must be an independently verified manifest of successful
    publishes to this exact retired broker, not a pattern or a user-entered list.
    Even a manifest cannot authorize deletion until the migration is verified.
    """
    base = base_topic.rstrip("/")
    if not base or any(ch in base for ch in "+#\x00"):
        raise ValueError("Invalid discovery prefix")
    known = {serial for serial in known_serials if isinstance(serial, str) and serial.isascii() and serial.isalnum()}
    manifest = set(published_topics)
    eligible = set()
    for serial in known:
        topic = f"{base}/device/{serial}/config"
        if topic in retained and _owned_discovery(retained[topic], serial):
            eligible.add(topic)
    for topic in manifest:
        if not isinstance(topic, str) or topic not in retained or any(ch in topic for ch in "+#\x00"):
            continue
        if not topic.startswith(base + "/"):
            continue
        parts = topic[len(base) + 1:].split("/")
        # Restrict manifest entries to this installation's exact device state,
        # configuration readback and legacy discovery namespaces. Never clear
        # retained command topics or the global Home Assistant status topic.
        if len(parts) == 3 and parts[0] == "grobro" and parts[1] in known:
            if parts[2] in {"availability", "online", "state", "serial", "type", "sw_version"}:
                eligible.add(topic)
        elif len(parts) == 5 and parts[1] == "grobro" and parts[2] in known and parts[4] == "get":
            eligible.add(topic)
        elif len(parts) == 4 and parts[1] == "grobro" and parts[3] == "config":
            if any(parts[2].startswith(serial + "_") for serial in known):
                eligible.add(topic)
    return sorted(eligible)
