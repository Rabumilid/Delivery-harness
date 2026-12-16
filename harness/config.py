"""Paths and settings. Secrets come only from the environment / .env (gitignored)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

HARNESS_NAME = "verified-delivery-harness"
HARNESS_VERSION = "0.1.0"
CONTRACT_VERSION = "1"

VAR_DIR = Path(os.environ.get("HARNESS_VAR_DIR", ROOT / "var"))
DB_PATH = Path(os.environ.get("HARNESS_DB", VAR_DIR / "harness.db"))
EVENTS_PATH = Path(os.environ.get("HARNESS_EVENTS", ROOT / "events.jsonl"))

FRONT_DOOR_PORT = int(os.environ.get("FRONT_DOOR_PORT", "8700"))
APP_BASE_PORT = int(os.environ.get("APP_BASE_PORT", "8710"))

REPO_URL = os.environ.get("REPO_URL", "")
EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "claude-haiku-5-5")

SIGNATURE_TOLERANCE_S = 300
DELIVER_WAIT_S = 100  # how long a duplicate request_id waits for the first one


def simhours_secret() -> str:
    return os.environ.get("SIMHOURS_SECRET", "")
