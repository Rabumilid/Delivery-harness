import pytest

from harness.world import WorldError, unwrap_envelope


def test_unwraps_response():
    env = {"ok": True, "data": {"status": "ok", "replayed": False, "tool": "t",
                                "response": {"text": "hi"}}, "error": None, "grade": None}
    assert unwrap_envelope("t", env) == {"text": "hi"}


def test_data_without_response():
    assert unwrap_envelope("view", {"ok": True, "data": {"run": {}}, "error": None}) == {"run": {}}


def test_error_raises():
    with pytest.raises(WorldError) as e:
        unwrap_envelope("t", {"ok": False, "data": None, "error": {"code": "invalid_args"}, "grade": None})
    assert not e.value.retryable


def test_other_payloads_untouched():
    p = {"message_id": "m", "ok": True}
    assert unwrap_envelope("x", p) is p
