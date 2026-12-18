import os
import socket
import subprocess
import sys
import time
from pathlib import Path

# Tests must never see the real .env (secrets, relay key): set before any harness import, and
# blank every real Sim Hours setting so test servers cannot reach the real relay or world.
os.environ["HARNESS_DOTENV"] = "/nonexistent/.env"
for _k in ("SIMHOURS_SECRET", "SIMHOURS_SIGNING_SECRET", "SIMHOURS_RELAY_URL",
           "SIMHOURS_RELAY_KEY", "ANTHROPIC_API_KEY", "MODEL_API_KEY"):
    os.environ.pop(_k, None)

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SECRET = "whsec_" + __import__("base64").b64encode(b"test-signing-key-32-bytes-long!!").decode()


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
        "HARNESS_NOTES_DIR": str(tmp_path / "notes"),
        "HARNESS_CONVERSATIONS_DIR": str(tmp_path / "conversations"),
        "HARNESS_DOTENV": str(tmp_path / "no.env"),
        "ALLOW_HTTP_WORLD": "1",
        "APP_IS_STUB": "0",
        "SIMHOURS_RELAY_URL": "",
        "SIMHOURS_RELAY_KEY": "",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from harness import config
    monkeypatch.setattr(config, "VAR_DIR", Path(env["HARNESS_VAR_DIR"]))
    monkeypatch.setattr(config, "DB_PATH", Path(env["HARNESS_DB"]))
    monkeypatch.setattr(config, "EVENTS_PATH", Path(env["HARNESS_EVENTS"]))
    return env


def _serve(module: str, env: dict, health_path: str = "/healthz"):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module, "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env={**os.environ, **env}, start_new_session=True,
        stderr=open(Path(env["HARNESS_VAR_DIR"]).parent / f"{module}.stderr", "ab"))
    import httpx
    for _ in range(150):
        try:
            httpx.get(f"http://127.0.0.1:{port}{health_path}")
            break
        except Exception:
            time.sleep(0.1)
    return proc, port


@pytest.fixture
def door_env(isolated_env, request):
    """Extra env for the door, via indirect parametrization or the default."""
    extra = getattr(request, "param", {}) or {}
    return {**isolated_env, **extra}


@pytest.fixture
def front_door(door_env):
    proc, port = _serve("harness.front_door:app", door_env)
    yield f"http://127.0.0.1:{port}/mcp"
    proc.terminate()
    proc.wait(5)
    # stop app versions started by that door
    import sqlite3
    try:
        for (pid,) in sqlite3.connect(door_env["HARNESS_DB"]).execute("SELECT pid FROM versions"):
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
    except Exception:
        pass


@pytest.fixture
def fake_world(isolated_env):
    env = {**isolated_env, "FAKE_FACTORY_TOKEN": "fact-secret-token-1",
           "FAKE_APP_TOKEN": "app-secret-token-2"}
    proc, port = _serve("fake_world.server:app", env, "/mcp")
    yield {"mcp_url": f"http://127.0.0.1:{port}/mcp", "factory_token": "fact-secret-token-1",
           "app_token": "app-secret-token-2", "expires_at": "2026-12-17T00:00:00Z"}
    proc.terminate()
    proc.wait(5)


# Tests that start real front-door / fake-world processes are end-to-end and slow.
_SLOW_FIXTURES = {"front_door", "fake_world"}


def pytest_collection_modifyitems(config, items):
    for item in items:
        if _SLOW_FIXTURES & set(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.slow)
