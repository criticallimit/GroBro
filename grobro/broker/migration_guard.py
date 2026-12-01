"""Fail-closed migration state assessment, before any retained cleanup.

The old MQTT broker can remain in service for unrelated clients. A source
listener change alone never authorizes cleaning the active HA target.
"""
from grobro.broker.retain_backup import endpoint_identity


def assess_migration(*, old_target, new_target, source_changed=False,
                     core_new_endpoint_verified=False, other_clients_verified=False,
                     old_grobro_publisher_stopped=False, bridge_isolation_verified=False,
                     new_telemetry_verified=False, new_commands_verified=False,
                     backup_verified=False):
    old = endpoint_identity(old_target)
    new = endpoint_identity(new_target)
    result = {"cleanup_allowed": False, "old_target": old, "new_target": new}
    if (old["host"], old["port"]) == (new["host"], new["port"]):
        return {**result, "reason": "source_only_keep_ha_topics" if source_changed else "same_target"}
    checks = (
        (core_new_endpoint_verified, "core_endpoint_unverified"),
        (other_clients_verified, "other_clients_unverified"),
        (old_grobro_publisher_stopped, "old_publisher_not_stopped"),
        (bridge_isolation_verified, "bridge_isolation_unverified"),
        (new_telemetry_verified, "telemetry_unverified"),
        (new_commands_verified, "commands_unverified"),
        (backup_verified, "backup_unverified"),
    )
    for verified, reason in checks:
        if verified is not True:
            return {**result, "reason": reason}
    # These are prerequisite assessments, not evidence that the remote
    # endpoints are distinct or that the old topic namespace is quiescent.
    # A runtime verifier must supply the evidence before deletion is wired.
    return {**result, "reason": "runtime_verification_required", "prerequisites_met": True}
