"""Append-only event log (events.jsonl). One write() per line, O_APPEND: safe across processes."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

from harness import config

_SECRET_KEYS = {"factory_token", "app_token", "token", "authorization", "secret", "api_key"}


def _is_secret_key(k: str) -> bool:
    k = k.lower()  # webhook_secret, factory_token, app_token, signing_secret, ...
    return k in _SECRET_KEYS or any(w in k for w in ("token", "secret", "password", "api_key"))


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("***" if _is_secret_key(k) else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def log(kind: str, **fields: Any) -> None:
    rec = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "mono": round(time.monotonic(), 3),
        "pid": os.getpid(),
        "kind": kind,
        **redact(fields),
    }
    line = (json.dumps(rec, default=str, separators=(",", ":")) + "\n").encode()
    path = config.EVENTS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
