from unittest.mock import Mock
import pytest
from grobro.cloud_setup import local_recovery as recovery


@pytest.mark.parametrize("match", [True, False])
def test_preflight_never_writes(monkeypatch, match):
    source = Mock()
    plan = {"serial": "0PVP123456"}
    read = Mock(return_value=plan)
    verify = Mock(return_value={"endpoint_matches_target": match, "reason": "test"})
    monkeypatch.setattr(recovery, "read_recovery_plan", read)
    monkeypatch.setattr(recovery, "verify_local_endpoint", verify)
    result = recovery.prepare_local_recovery(source, plan["serial"], confirmed=True)
    assert result["prepared"] is match
    assert result["write_allowed"] is False
    assert result["writes_performed"] is False
    assert result["recovery_verified"] is False
    verify.assert_called_once_with(source, plan)
    source.send_config_message.assert_not_called()


def test_no_confirmation_no_read(monkeypatch):
    read = Mock()
    monkeypatch.setattr(recovery, "read_recovery_plan", read)
    with pytest.raises(ValueError):
        recovery.prepare_local_recovery(Mock(), "0PVP123456")
    read.assert_not_called()
