"""Recovery preflight: verify saved endpoint and local device without writes.

A cloud migration must not be enabled merely because a device can be read.
The actual rollback requires independent firmware and reconnection validation.
"""
from grobro.cloud_setup.endpoint_journal import read_recovery_plan
from grobro.cloud_setup.local_endpoint_probe import verify_local_endpoint


def prepare_local_recovery(source, serial, *, confirmed=False, directory=None):
    if confirmed is not True:
        raise ValueError("Recovery preparation confirmation required")
    plan = read_recovery_plan(serial, directory=directory)
    result = verify_local_endpoint(source, plan)
    return {
        "prepared": result.get("endpoint_matches_target") is True,
        "endpoint_matches_target": result.get("endpoint_matches_target") is True,
        "reason": result.get("reason"),
        "write_allowed": False,
        "writes_performed": False,
        "recovery_verified": False,
    }


def evaluate_recovery_result(plan, *, dispatch_accepted, original_endpoint_observation=None):
    """Classify a recovery attempt without issuing writes.

    A future firmware-validated executor must independently observe a new
    connection to the original broker and obtain fresh R17/R18 readback.
    The local transport accepting a packet, an ACK, or a disconnect alone
    cannot establish success. Never retry a potentially accepted write.
    """
    if dispatch_accepted is not True:
        return {"stage": "dispatch_unconfirmed", "recovery_verified": False,
                "retry_allowed": False, "write_allowed": False}
    evidence = original_endpoint_observation
    if not isinstance(evidence, dict):
        return {"stage": "awaiting_original_endpoint", "recovery_verified": False,
                "retry_allowed": False, "write_allowed": False}
    if (evidence.get("serial") != plan["serial"]
            or evidence.get("fresh_connection") is not True
            or evidence.get("fresh_readback") is not True
            or evidence.get("endpoint") != plan["previous"]):
        return {"stage": "original_endpoint_unconfirmed", "recovery_verified": False,
                "retry_allowed": False, "write_allowed": False}
    return {"stage": "matching_recovery_evidence", "recovery_verified": False,
            "retry_allowed": False, "write_allowed": False,
            "reason": "independent_runtime_verification_required"}


def execute_local_recovery(source, serial, *, confirmed=False, directory=None):
    """Attempt a single local R17 rollback, only after fresh endpoint readback.

    Local packet acceptance does not prove that the original broker is reached.
    """
    from grobro.cloud_setup.endpoint_journal import reserve_endpoint_attempt
    from grobro.broker.transport import BuiltinTransport
    from grobro.grobro.builder import build_config_write_packet
    if confirmed is not True:
        raise ValueError("Explicit experimental recovery confirmation required")
    plan = read_recovery_plan(serial, directory=directory)
    result = verify_local_endpoint(source, plan)
    if result.get("endpoint_matches_target") is not True:
        raise ValueError("Current local endpoint not verified")
    identity = result.get("connection_identity")
    if not isinstance(source._client, BuiltinTransport) or not isinstance(identity, tuple) or len(identity) != 2:
        raise ValueError("Verified local session required")
    packet = build_config_write_packet(serial, 17, plan["previous"]["host"])
    reserve_endpoint_attempt(serial, "recovery", directory=directory)
    accepted = False
    try:
        accepted = source._client.broker.publish_to_session(f"s/33/{serial}", packet, identity)
    except (RuntimeError, ValueError, OSError):
        pass
    return {**evaluate_recovery_result(plan, dispatch_accepted=accepted),
            "dispatch_accepted": accepted is True, "write_attempted": True}
