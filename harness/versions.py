"""Start app versions as separate uvicorn processes on their own ports; health-check them."""
from __future__ import annotations

from pathlib import Path

import asyncio
import os
import socket
import subprocess
import sys
import time

import httpx

from harness import config, events, store
from harness.factory.gitprovider import child_env

_procs: dict[tuple[str, str], subprocess.Popen] = {}


def free_port(start: int | None = None) -> int:
    used = {r["port"] for r in store.query("SELECT port FROM versions")}
    p = start or config.APP_BASE_PORT
    while True:
        if p not in used:
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", p))
                    return p
                except OSError:
                    pass
        p += 1


async def health(port: int, timeout: float = 2.0) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get(f"http://127.0.0.1:{port}/health")
            return r.json() if r.status_code == 200 else None
    except Exception:
        return None


async def start(product_id: str, version: str, wait_s: float = 30.0, *,
                pack_dir: "Path | str | None" = None, extra_env: dict | None = None) -> int:
    """Start (or reuse) a version process; return its port once healthy. With pack_dir the process
    is the generic kernel server running that domain pack; without it, the Halden app."""
    row = store.query_one("SELECT port FROM versions WHERE product_id=? AND version=?",
                          (product_id, version))
    if row:
        h = await health(row["port"])
        if h and h.get("version") == version and h.get("product_id") == product_id:
            return row["port"]
    port = free_port()
    # app processes never see the git/bot token (product code runs there)
    env = dict(child_env(), APP_VERSION=version, APP_PRODUCT_ID=product_id)
    module = "app.server:app"
    if pack_dir is not None:
        module = "harness.kernel.server:app"
        env["APP_PACK_DIR"] = str(pack_dir)
    env.update(extra_env or {})
    log_path = config.VAR_DIR / f"app-{product_id}-{version}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", module, "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=config.ROOT, env=env, stdout=open(log_path, "ab"), stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _procs[(product_id, version)] = proc
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO versions VALUES (?,?,?,?,?,?)",
                  (product_id, version, port, proc.pid, "starting", time.time()))
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"version {version} exited early; see {log_path}")
        h = await health(port)
        if h and h.get("version") == version:
            with store.tx() as c:
                c.execute("UPDATE versions SET status='healthy' WHERE product_id=? AND version=?",
                          (product_id, version))
            events.log("version_started", product_id=product_id, version=version, port=port,
                       pid=proc.pid)
            return port
        await asyncio.sleep(0.25)
    proc.terminate()
    raise RuntimeError(f"version {version} failed health check on port {port}")


def stop(product_id: str, version: str) -> None:
    proc = _procs.pop((product_id, version), None)
    if proc and proc.poll() is None:
        proc.terminate()
    with store.tx() as c:
        c.execute("UPDATE versions SET status='stopped' WHERE product_id=? AND version=?",
                  (product_id, version))
    events.log("version_stopped", product_id=product_id, version=version)


def stop_all() -> None:
    for (pid_, ver) in list(_procs):
        stop(pid_, ver)
