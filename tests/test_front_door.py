import asyncio
import hashlib
import hmac
import time

from harness.front_door import verify_request
from harness.signed_client import call, sign_headers, signed_client, standard_webhook_headers
from tests.conftest import SECRET

BODY = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}'


def _h(body=BODY, secret=SECRET, t=None):
    return {k.lower(): v for k, v in sign_headers(secret, body, t).items()}


def test_signature_ok():
    ok, why = verify_request(_h(), BODY, SECRET)
    assert ok and why.startswith("ok: v1[0]")


def test_bad_bearer():
    h = _h()
    h["authorization"] = "Bearer nope"
    assert not verify_request(h, BODY, SECRET)[0]


def test_unsigned_says_so():
    ok, why = verify_request({}, BODY, SECRET)
    assert not ok and why.startswith("unsigned request")


def test_tampered_body():
    assert verify_request(_h(), BODY + b" ", SECRET)[1] == "bad signature"


def test_stale_timestamp():
    t = int(time.time()) - 301
    assert "tolerance" in verify_request(_h(t=t), BODY, SECRET)[1]
    t = int(time.time()) - 299
    assert verify_request(_h(t=t), BODY, SECRET)[0]


def test_signature_is_over_t_dot_body():
    t = int(time.time())
    v1 = hmac.new(SECRET.encode(), f"{t}.".encode() + BODY, hashlib.sha256).hexdigest()
    h = {"authorization": f"Bearer {SECRET}", "x-simhours-signature": f"t={t},v1={v1}"}
    assert verify_request(h, BODY, SECRET)[0]


WORLD = {"mcp_url": "http://127.0.0.1:1/mcp", "factory_token": "f", "app_token": "a",
         "expires_at": "2026-12-17T00:00:00Z"}


async def test_contract_roundtrip(front_door):
    async with signed_client(front_door, SECRET) as c:
        d = await call(c, "describe")
        assert d["contract_version"] == "1"
        args = dict(order_id="o1", run_id="r1", kind="new_product", client_name="Halden Trail",
                    request_text="build", world=WORLD, virtual_now="2026-11-20T09:00:00-05:00")
        a1 = await call(c, "submit_order", **args)
        a2 = await call(c, "submit_order", **args)
        await asyncio.sleep(1)  # state moves on in between; the answer must not
        a2 = await call(c, "submit_order", **args)
        assert a1["accepted"] and a1 == a2
        st = await call(c, "order_status", order_id="o1")
        assert st["state"] in {"queued", "discovering", "building", "testing", "deploying",
                               "live", "failed"}
        r = await call(c, "deliver", product_id="unknown", request_id="x1", kind="ticket.created",
                       virtual_now="2026-11-20T09:00:00-05:00", payload={})
        assert r["status"] == "rejected" and r["request_id"] == "x1"


def _sw(body=BODY, secret=SECRET, t=None):
    return {k.lower(): v for k, v in standard_webhook_headers(secret, body, t=t).items()}


def test_standard_webhooks_ok():
    ok, why = verify_request(_sw(), BODY, SECRET)
    assert ok and why == "ok: standard-webhooks v1"


def test_standard_webhooks_matches_library_example():
    # Library's verify is the reference; our client signs with sign(), door verifies.
    from standardwebhooks.webhooks import Webhook
    h = _sw()
    Webhook(SECRET).verify(BODY, h)  # raises if wrong
    assert verify_request(h, BODY, SECRET)[0]


def test_standard_webhooks_tampered_wrong_key_stale():
    assert not verify_request(_sw(), BODY + b" ", SECRET)[0]
    other = "whsec_" + __import__("base64").b64encode(b"x" * 32).decode()
    assert not verify_request(_sw(secret=other), BODY, SECRET)[0]
    assert not verify_request(_sw(t=int(time.time()) - 400), BODY, SECRET)[0]


def test_standard_webhooks_without_bearer_is_enough():
    h = _sw()
    assert "authorization" not in h and verify_request(h, BODY, SECRET)[0]


async def test_legacy_form_still_accepted(front_door):
    async with signed_client(front_door, SECRET, form="legacy") as c:
        assert (await call(c, "describe"))["contract_version"] == "1"


async def test_challenge_answered(front_door):
    import httpx
    from standardwebhooks.webhooks import Webhook
    async with httpx.AsyncClient() as h:
        r = await h.post(front_door, content=b"", headers={"webhook-challenge": "abc123"})
    assert r.status_code == 200
    Webhook(SECRET).verify_endpoint_verification_response("abc123",
                                                          r.headers["webhook-challenge-response"])


async def test_unsigned_rejected(front_door):
    import httpx
    async with httpx.AsyncClient() as h:
        r = await h.post(front_door, content=BODY, headers={"Authorization": f"Bearer {SECRET}"})
    assert r.status_code == 401
