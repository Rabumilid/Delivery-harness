import time
from datetime import datetime, timezone

from harness.orders import build_deadline


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def test_deadline_uses_phase_limit_and_expires_at_earliest():
    now = time.time()
    o = {"created": now - 100, "world": {"expires_at": iso(now + 7200)}}
    snap = {"view": {"data": {"run": {"phase": {"real_limit_s": 3600}}}}}
    d, src = build_deadline(o, snap)
    assert abs(d - (now + 3500)) < 2 and len(src) == 2
    o["world"]["expires_at"] = iso(now + 600)
    assert abs(build_deadline(o, snap)[0] - (now + 600)) < 2


def test_deadline_ignores_virtual_past_expiry_and_defaults():
    now = time.time()
    o = {"created": now, "world": {"expires_at": "2026-01-05T08:00:00+00:00"}}
    d, src = build_deadline(o, {})
    assert abs(d - (now + 3600)) < 2 and src == ["default 3600 s"]
