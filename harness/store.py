"""SQLite store shared by the front door and the app versions (WAL, one connection per call)."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from harness import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
  order_id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, product_id TEXT, client_name TEXT,
  request_text TEXT, world_json TEXT, virtual_now TEXT, model_gateway_json TEXT,
  state TEXT, stage TEXT, note TEXT, release_json TEXT, created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS deliveries (
  request_id TEXT PRIMARY KEY, product_id TEXT, kind TEXT, virtual_now TEXT, payload_json TEXT,
  state TEXT, response_json TEXT, version TEXT, created REAL, updated REAL,
  bg INTEGER DEFAULT 0, final_json TEXT, final_at REAL
);
CREATE TABLE IF NOT EXISTS messages (
  webhook_id TEXT PRIMARY KEY, state TEXT, rpc_method TEXT, tool TEXT, status INTEGER,
  rpc_json TEXT, created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS world_events (
  event_key TEXT PRIMARY KEY, webhook_ids TEXT, product_id TEXT, type TEXT, envelope_json TEXT,
  source TEXT, received REAL, done_json TEXT, done REAL
);
CREATE TABLE IF NOT EXISTS world_webhook_ids (webhook_id TEXT PRIMARY KEY, event_key TEXT);
CREATE TABLE IF NOT EXISTS decisions (
  ticket_key TEXT PRIMARY KEY, product_id TEXT, ticket_id TEXT, policy_version TEXT,
  state TEXT, status TEXT, summary TEXT, plan_json TEXT, facts_json TEXT, created REAL,
  updated REAL
);
CREATE TABLE IF NOT EXISTS effects (
  idem_key TEXT PRIMARY KEY, ticket_key TEXT, action TEXT, args_json TEXT, state TEXT,
  result_json TEXT, created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS approvals (
  approval_id TEXT PRIMARY KEY, ticket_key TEXT, line_id TEXT, amount INTEGER,
  after_json TEXT, state TEXT, decision TEXT, created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS policy_versions (
  product_id TEXT, version TEXT, effective_from TEXT, params_json TEXT, source TEXT,
  PRIMARY KEY (product_id, version)
);
CREATE TABLE IF NOT EXISTS routes (
  product_id TEXT PRIMARY KEY, version TEXT, port INTEGER, order_id TEXT, updated REAL
);
CREATE TABLE IF NOT EXISTS versions (
  product_id TEXT, version TEXT, port INTEGER, pid INTEGER, status TEXT, started REAL,
  PRIMARY KEY (product_id, version)
);
"""

_initialized: set[str] = set()


def connect() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)  # autocommit; explicit BEGIN
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    if str(path) not in _initialized:
        conn.executescript(SCHEMA)
        for ddl in ("ALTER TABLE orders ADD COLUMN transport TEXT",):  # migrations
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError:
                pass
        _initialized.add(str(path))
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """Write transaction taken up front (BEGIN IMMEDIATE) so check-then-insert is atomic."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def query(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    conn = connect()
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def query_one(sql: str, args: tuple = ()) -> sqlite3.Row | None:
    rows = query(sql, args)
    return rows[0] if rows else None


# ---------------------------------------------------------------- orders

def insert_order(o: dict[str, Any]) -> bool:
    """Insert once. Returns True if new, False if this order_id was already known."""
    now = time.time()
    with tx() as c:
        if c.execute("SELECT 1 FROM orders WHERE order_id=?", (o["order_id"],)).fetchone():
            return False
        c.execute(
            "INSERT INTO orders (order_id, run_id, kind, product_id, client_name, request_text, "
            "world_json, virtual_now, model_gateway_json, state, stage, note, release_json, "
            "created, updated, transport) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (o["order_id"], o.get("run_id"), o.get("kind"), o.get("product_id"), o.get("client_name"),
             o.get("request_text"), json.dumps(o.get("world") or {}), o.get("virtual_now"),
             json.dumps(o.get("model_gateway")), "queued", "accepted", "", None, now, now,
             o.get("transport")),
        )
        return True


def get_order(order_id: str) -> dict[str, Any] | None:
    r = query_one("SELECT * FROM orders WHERE order_id=?", (order_id,))
    if not r:
        return None
    d = dict(r)
    d["world"] = json.loads(d.pop("world_json") or "{}")
    d["model_gateway"] = json.loads(d.pop("model_gateway_json") or "null")
    d["release"] = json.loads(d.pop("release_json") or "null")
    return d


def update_order(order_id: str, **fields: Any) -> None:
    if "release" in fields:
        fields["release_json"] = json.dumps(fields.pop("release"))
    fields["updated"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with tx() as c:
        c.execute(f"UPDATE orders SET {cols} WHERE order_id=?", (*fields.values(), order_id))


def orders_for_product(product_id: str) -> list[dict[str, Any]]:
    rows = query("SELECT order_id FROM orders WHERE product_id=? ORDER BY created", (product_id,))
    return [get_order(r["order_id"]) for r in rows]  # type: ignore[misc]


# ---------------------------------------------------------------- deliveries (door idempotency)

STALE_PENDING_S = 150.0


def claim_delivery(request_id: str, product_id: str, kind: str, virtual_now: str,
                   payload: Any) -> tuple[str, dict[str, Any] | None]:
    """Atomically claim a request_id.

    Returns ("new", None) if we own it now, ("done", response) if already answered,
    ("pending", None) if another call is working on it.
    """
    now = time.time()
    with tx() as c:
        r = c.execute("SELECT state, response_json, updated FROM deliveries WHERE request_id=?",
                      (request_id,)).fetchone()
        if r is None:
            c.execute("INSERT INTO deliveries (request_id, product_id, kind, virtual_now, "
                      "payload_json, state, created, updated) VALUES (?,?,?,?,?,?,?,?)",
                      (request_id, product_id, kind, virtual_now, json.dumps(payload), "pending",
                       now, now))
            return "new", None
        if r["state"] == "done":
            return "done", json.loads(r["response_json"])
        if now - r["updated"] > STALE_PENDING_S:  # owner died: take over
            c.execute("UPDATE deliveries SET updated=? WHERE request_id=?", (now, request_id))
            return "new", None
        return "pending", None


def finish_delivery(request_id: str, response: dict[str, Any], background: bool = False) -> None:
    """Store the answer given to Sim Hours. background=True: work continues after the answer."""
    with tx() as c:
        c.execute("UPDATE deliveries SET state='done', response_json=?, version=?, updated=?, bg=? "
                  "WHERE request_id=?",
                  (json.dumps(response), response.get("served_by_version"), time.time(),
                   1 if background else 0, request_id))


def record_final(request_id: str, result: dict[str, Any]) -> None:
    """Outcome of the actual work (may arrive after the door already answered `deferred`)."""
    with tx() as c:
        c.execute("UPDATE deliveries SET final_json=?, final_at=? WHERE request_id=?",
                  (json.dumps(result), time.time(), request_id))


def recover_deliveries_on_startup() -> list[dict[str, Any]]:
    """Single door process: any `pending` row lost its owner, so drop the claim (a retry re-runs
    it). Rows answered `deferred` whose background work never finished are returned to resume."""
    with tx() as c:
        c.execute("DELETE FROM deliveries WHERE state='pending'")
        c.execute("DELETE FROM messages WHERE state='pending'")
        rows = c.execute("SELECT * FROM deliveries WHERE bg=1 AND final_json IS NULL").fetchall()
    return [dict(r) for r in rows]


def release_delivery(request_id: str) -> None:
    """Drop a pending claim after an internal failure so a retry can run it again."""
    with tx() as c:
        c.execute("DELETE FROM deliveries WHERE request_id=? AND state='pending'", (request_id,))


def get_delivery(request_id: str) -> dict[str, Any] | None:
    r = query_one("SELECT * FROM deliveries WHERE request_id=?", (request_id,))
    return dict(r) if r else None


# ---------------------------------------------------------------- messages (webhook-id dedupe)

def claim_message(webhook_id: str, rpc_method: str | None, tool: str | None
                  ) -> tuple[str, dict[str, Any] | None]:
    """("new", None) | ("done", stored) | ("pending", None). Stale pending rows are taken over."""
    now = time.time()
    with tx() as c:
        r = c.execute("SELECT * FROM messages WHERE webhook_id=?", (webhook_id,)).fetchone()
        if r is None:
            c.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)",
                      (webhook_id, "pending", rpc_method, tool, None, None, now, now))
            return "new", None
        if r["state"] == "done":
            return "done", dict(r)
        if now - r["updated"] > STALE_PENDING_S:
            c.execute("UPDATE messages SET updated=? WHERE webhook_id=?", (now, webhook_id))
            return "new", None
        return "pending", None


def finish_message(webhook_id: str, status: int, rpc: dict[str, Any] | None) -> None:
    with tx() as c:
        c.execute("UPDATE messages SET state='done', status=?, rpc_json=?, updated=? "
                  "WHERE webhook_id=?", (status, json.dumps(rpc) if rpc else None, time.time(),
                                         webhook_id))


def drop_message(webhook_id: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM messages WHERE webhook_id=? AND state='pending'", (webhook_id,))


def get_message(webhook_id: str) -> dict[str, Any] | None:
    r = query_one("SELECT * FROM messages WHERE webhook_id=?", (webhook_id,))
    return dict(r) if r else None


# ---------------------------------------------------------------- world events (webhooks)

def record_world_event(webhook_id: str | None, key: str | None, product_id: str | None,
                       envelope: dict[str, Any], source: str) -> bool:
    """True if this event is new (by webhook-id AND by event key)."""
    key = key or f"webhook:{webhook_id}"
    with tx() as c:
        if webhook_id and c.execute("SELECT 1 FROM world_webhook_ids WHERE webhook_id=?",
                                    (webhook_id,)).fetchone():
            return False
        if webhook_id:
            c.execute("INSERT INTO world_webhook_ids VALUES (?,?)", (webhook_id, key))
        if c.execute("SELECT 1 FROM world_events WHERE event_key=?", (key,)).fetchone():
            return False
        c.execute("INSERT INTO world_events VALUES (?,?,?,?,?,?,?,?,?)",
                  (key, webhook_id, product_id, envelope.get("type"), json.dumps(envelope),
                   source, time.time(), None, None))
        return True


def mark_world_event_done(key: str, result: dict[str, Any]) -> None:
    with tx() as c:
        c.execute("UPDATE world_events SET done_json=?, done=? WHERE event_key=?",
                  (json.dumps(result), time.time(), key))
