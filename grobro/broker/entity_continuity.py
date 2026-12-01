"""Read-only entity continuity checks for MQTT broker migration.

Registry identity must come from Home Assistant's entity registry, not guessed
entity IDs or friendly names. A state snapshot is not proof of fresh telemetry.
"""


def capture_entities(registry, expected_unique_ids):
    expected = set(expected_unique_ids)
    if not expected or not isinstance(registry, list):
        raise ValueError("Expected MQTT entity registry entries required")
    found = {}
    for entry in registry:
        if not isinstance(entry, dict) or entry.get("platform") != "mqtt":
            continue
        uid = entry.get("unique_id")
        if not isinstance(uid, str) or uid not in expected:
            continue
        entity_id = entry.get("entity_id")
        if uid in found or not isinstance(entity_id, str) or "." not in entity_id:
            raise ValueError("Ambiguous MQTT entity identity")
        found[uid] = {"entity_id": entity_id, "device_id": entry.get("device_id"),
                      "disabled": entry.get("disabled_by") is not None}
    if set(found) != expected:
        raise ValueError("Expected MQTT entity registry entries missing")
    if len({item["entity_id"] for item in found.values()}) != len(found):
        raise ValueError("Duplicate entity identifier")
    return found


def compare_entities(before, registry, states):
    """Report preserved entity/device identities and currently usable states."""
    after = capture_entities(registry, before)
    if not isinstance(states, list):
        raise ValueError("Invalid Home Assistant state response")
    values = {row["entity_id"]: row.get("state") for row in states
              if isinstance(row, dict) and isinstance(row.get("entity_id"), str)}
    changed = []
    unavailable = []
    for uid, previous in before.items():
        current = after[uid]
        if current != previous:
            changed.append(uid)
        if not current["disabled"] and values.get(current["entity_id"]) in (None, "unknown", "unavailable"):
            unavailable.append(uid)
    return {"identity_preserved": not changed, "changed_count": len(changed),
            "unavailable_count": len(unavailable), "entity_count": len(before),
            "fresh_telemetry_verified": False, "commands_verified": False,
            "cleanup_allowed": False}
