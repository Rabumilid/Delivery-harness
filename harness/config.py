"""Paths and settings. Secrets come only from the environment / .env (gitignored)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DOTENV_PATH = Path(os.environ.get("HARNESS_DOTENV", ROOT / ".env"))
load_dotenv(DOTENV_PATH)

HARNESS_NAME = "verified-delivery-harness"
HARNESS_VERSION = "0.1.0"
CONTRACT_VERSION = "1"

VAR_DIR = Path(os.environ.get("HARNESS_VAR_DIR", ROOT / "var"))
DB_PATH = Path(os.environ.get("HARNESS_DB", VAR_DIR / "harness.db"))
EVENTS_PATH = Path(os.environ.get("HARNESS_EVENTS", ROOT / "events.jsonl"))
NOTES_DIR = Path(os.environ.get("HARNESS_NOTES_DIR", ROOT / "notes"))
CONVERSATIONS_DIR = Path(os.environ.get("HARNESS_CONVERSATIONS_DIR", ROOT / "conversations"))

FRONT_DOOR_PORT = int(os.environ.get("FRONT_DOOR_PORT", "8700"))
APP_BASE_PORT = int(os.environ.get("APP_BASE_PORT", "8710"))

REPO_URL = os.environ.get("REPO_URL", "")
EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "claude-haiku-5-5")

# json: plain JSON responses; sse: SSE with keepalive pings when a call runs past 15 s.
RESPONSE_MODE = os.environ.get("RESPONSE_MODE", "sse").strip().lower()
if RESPONSE_MODE not in ("json", "sse"):
    raise SystemExit(f"RESPONSE_MODE must be json or sse, got {RESPONSE_MODE!r}")

SIGNATURE_TOLERANCE_S = 300
# deliver answers within this budget; unfinished work answers `deferred` and continues in background
# contract deadline is 60 s by default; answer well inside it (tunnel/relay overhead)
DELIVER_BUDGET_S = float(os.environ.get("DELIVER_BUDGET_S", "45"))
DELIVER_WAIT_S = DELIVER_BUDGET_S + 5  # how long a duplicate request_id waits for the first one
BACKGROUND_WORK_S = 900.0  # how long background delivery work keeps retrying the app
PAYLOAD_SAMPLES_PER_TOOL = 60
# Contract guide: during Check contract world.mcp_url is synthetic; only call https:// worlds.
# Tests set ALLOW_HTTP_WORLD=1 to reach the local fake world.
ALLOW_HTTP_WORLD = os.environ.get("ALLOW_HTTP_WORLD") == "1"


def world_url_ok(url: str | None) -> bool:
    if not url:
        return False
    return url.startswith("https://") or (ALLOW_HTTP_WORLD and url.startswith("http://127.0.0.1"))


def simhours_secret() -> str:
    """Signing secret (whsec_...): SIMHOURS_SIGNING_SECRET, else SIMHOURS_SECRET. From the
    environment, else re-read .env (so adding it to .env needs no code change)."""
    file_vals = dotenv_values(DOTENV_PATH) if DOTENV_PATH.exists() else {}
    for key in ("SIMHOURS_SIGNING_SECRET", "SIMHOURS_SECRET"):
        s = os.environ.get(key) or file_vals.get(key) or ""
        if s:
            return s
    return ""


def relay_settings() -> tuple[str, str]:
    """(SIMHOURS_RELAY_URL, SIMHOURS_RELAY_KEY) from the environment or .env; '' when unset."""
    file_vals = dotenv_values(DOTENV_PATH) if DOTENV_PATH.exists() else {}
    url = (os.environ.get("SIMHOURS_RELAY_URL") or file_vals.get("SIMHOURS_RELAY_URL") or "").strip()
    key = (os.environ.get("SIMHOURS_RELAY_KEY") or file_vals.get("SIMHOURS_RELAY_KEY") or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return url, key


def model_api_key() -> str:
    """MODEL_API_KEY (Anthropic) from the environment, else .env. Empty -> keyword extraction only."""
    file_vals = dotenv_values(DOTENV_PATH) if DOTENV_PATH.exists() else {}
    return (os.environ.get("MODEL_API_KEY") or file_vals.get("MODEL_API_KEY") or "").strip()


RUN_LOCK = VAR_DIR / "run-active.lock"


def run_lock_set(run_id: str, order_id: str) -> None:
    """A Sim Hours run is active: never restart the front door or relay (scripts check this)."""
    import json as _json
    import time as _time
    RUN_LOCK.parent.mkdir(parents=True, exist_ok=True)
    RUN_LOCK.write_text(_json.dumps({"run_id": run_id, "order_id": order_id, "since": _time.time()}))


def run_lock_clear() -> None:
    RUN_LOCK.unlink(missing_ok=True)
