"""Read observation tests; no physical Growatt devices or write commands."""
import pytest
from grobro.broker.read_observation import observe_read, note_request, note_dispatch, note_response


def test_response_before_dispatch_confirmation():
    with observe_read("DEVICE1", "power", b"nonce") as item:
        assert note_request("DEVICE1", "power", b"nonce", False) is item
        note_response("DEVICE1", "power")
        assert not item.done.is_set()
        note_dispatch(item, True)
        assert item.done.is_set()


def test_only_exact_fresh_request():
    with observe_read("DEVICE1", "power", b"nonce") as item:
        note_response("DEVICE1", "power")
        assert not item.response
        for args in [("DEVICE2", "power", b"nonce", False),
                     ("DEVICE1", "other", b"nonce", False),
                     ("DEVICE1", "power", b"wrong", False),
                     ("DEVICE1", "power", b"nonce", True)]:
            assert note_request(*args) is None
        assert not item.requested
        assert note_request("DEVICE1", "power", b"nonce", False) is item
        note_dispatch(item, True)
        note_response("DEVICE2", "power")
        note_response("DEVICE1", "other")
        assert not item.done.is_set()
        note_response("DEVICE1", "power")
        assert item.done.is_set()


def test_failed_dispatch_cannot_confirm():
    with observe_read("DEVICE1", "power", b"nonce") as item:
        note_request("DEVICE1", "power", b"nonce", False)
        note_dispatch(item, False)
        note_response("DEVICE1", "power")
        assert not item.done.is_set()


def test_observation_exclusive_and_released():
    with observe_read("DEVICE1", "power", b"nonce"):
        with pytest.raises(RuntimeError):
            with observe_read("DEVICE2", "power", b"other"):
                pass
    with observe_read("DEVICE2", "power", b"other") as item:
        assert not item.requested
