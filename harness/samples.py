"""Keep the first N raw inbound payloads per tool (tokens removed) in notes/payload_samples/."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from harness import config, events

_counts: dict[str, int] = {}


def _bucket(msg: dict[str, Any]) -> str:
    if msg.get("method") != "tools/call":
        return f"rpc.{msg.get('method')}"
    params = msg.get("params") or {}
    tool = str(params.get("name"))
    args = params.get("arguments") or {}
    if tool == "deliver" and args.get("kind"):
        return f"deliver.{args['kind']}"  # one bucket per webhook kind
    return tool


def save_raw(bucket: str, obj: Any, secrets: list[str] | None = None) -> None:
    """Save one sample of an already-parsed object (relay items, webhook envelopes)."""
    bucket = re.sub(r"[^A-Za-z0-9_.-]", "_", bucket)[:80]
    d = config.NOTES_DIR / "payload_samples" / bucket
    if bucket not in _counts:
        _counts[bucket] = len(list(d.glob("*.json"))) if d.exists() else 0
    if _counts[bucket] >= config.PAYLOAD_SAMPLES_PER_TOOL:
        return
    _counts[bucket] += 1
    from harness.world import scrub
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{_counts[bucket]:03d}-{int(time.time())}.json").write_text(
        json.dumps(scrub(obj, (secrets or []) + [config.simhours_secret()]), indent=2))
    events.log("payload_sample", bucket=bucket, n=_counts[bucket])


def save(body: bytes) -> None:
    try:
        msg = json.loads(body)
    except Exception:
        return
    if not isinstance(msg, dict):
        return
    bucket = re.sub(r"[^A-Za-z0-9_.-]", "_", _bucket(msg))[:80]
    d = config.NOTES_DIR / "payload_samples" / bucket
    if bucket not in _counts:
        _counts[bucket] = len(list(d.glob("*.json"))) if d.exists() else 0
    if _counts[bucket] >= config.PAYLOAD_SAMPLES_PER_TOOL:
        return
    _counts[bucket] += 1
    args = ((msg.get("params") or {}).get("arguments") or {})
    world = args.get("world") if isinstance(args, dict) else None
    secrets = [str(world.get(k) or "") for k in ("factory_token", "app_token")] \
        if isinstance(world, dict) else []
    from harness.world import scrub
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{_counts[bucket]:03d}-{int(time.time())}.json").write_text(
        json.dumps(scrub(msg, secrets + [config.simhours_secret()]), indent=2))
    events.log("payload_sample", bucket=bucket, n=_counts[bucket])
