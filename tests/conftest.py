import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SECRET = "test-secret"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    env = {
        "HARNESS_VAR_DIR": str(tmp_path / "var"),
        "HARNESS_DB": str(tmp_path / "var" / "harness.db"),
        "HARNESS_EVENTS": str(tmp_path / "events.jsonl"),
        "SIMHOURS_SECRET": SECRET,
        "APP_BASE_PORT": str(_free_port()),
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from harness import config
    monkeypatch.setattr(config, "VAR_DIR", Path(env["HARNESS_VAR_DIR"]))
    monkeypatch.setattr(config, "DB_PATH", Path(env["HARNESS_DB"]))
    monkeypatch.setattr(config, "EVENTS_PATH", Path(env["HARNESS_EVENTS"]))
    return env


@pytest.fixture
def front_door(isolated_env):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "harness.front_door:app", "--port", str(port),
         "--log-level", "warning"],
        cwd=ROOT, env={**os.environ, **isolated_env}, start_new_session=True)
    import httpx
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz").status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp"
    proc.terminate()
    proc.wait(5)
    # stop app versions started by that door
    import sqlite3
    try:
        for (pid,) in sqlite3.connect(isolated_env["HARNESS_DB"]).execute("SELECT pid FROM versions"):
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
    except Exception:
        pass
