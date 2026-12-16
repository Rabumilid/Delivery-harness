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


def test_redact_world_secrets():
    from harness.events import redact
    r = redact({"args": {"world": {"factory_token": "a", "app_token": "b", "webhook_secret": "whsec_x",
                                    "mcp_url": "u"}, "idempotency_key": "k"}})
    w = r["args"]["world"]
    assert w["factory_token"] == w["app_token"] == w["webhook_secret"] == "***" and w["mcp_url"] == "u"
    assert r["args"]["idempotency_key"] == "k"
