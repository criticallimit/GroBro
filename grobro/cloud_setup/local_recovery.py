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
