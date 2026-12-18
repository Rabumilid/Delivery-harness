"""Factory tables (ledger, model calls, cache, small key-value state) in the harness DB file.

Kept in its own module so the live kernel's store (harness/store.py) is untouched: same SQLite
file (config.DB_PATH, WAL), separate schema, created on first use.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from harness import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS stage_runs (
  id TEXT PRIMARY KEY, run_id TEXT, product_id TEXT, order_id TEXT, stage TEXT, harness TEXT,
  provider TEXT, model TEXT, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0, cost_estimated INTEGER DEFAULT 0, model_calls INTEGER DEFAULT 0,
  seconds REAL, outcome TEXT, commit_sha TEXT, routing_reason TEXT, input_hash TEXT,
  started REAL, ended REAL
);
CREATE TABLE IF NOT EXISTS model_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, run_id TEXT, product_id TEXT, stage TEXT,
  stage_run_id TEXT, provider TEXT, model TEXT, outcome TEXT, latency_s REAL,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, cost_estimated INTEGER,
  cache_hit INTEGER, escalated_from TEXT, reason TEXT
);
CREATE INDEX IF NOT EXISTS model_calls_run ON model_calls (run_id, stage);
CREATE TABLE IF NOT EXISTS model_cache (
  key TEXT PRIMARY KEY, stage TEXT, model TEXT, response_json TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS factory_kv (k TEXT PRIMARY KEY, v TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS factory_orders (
  order_id TEXT PRIMARY KEY, product_id TEXT, kind TEXT, state TEXT, stage_index INTEGER,
  iteration INTEGER, artifacts TEXT, candidates TEXT, done_hashes TEXT, started REAL,
  build_deadline REAL, release_deadline REAL, updated REAL, note TEXT, release_version TEXT
);
"""

_initialized: set[str] = set()
# columns added after the first schema; applied once per DB file (ALTER TABLE ADD COLUMN)
MIGRATIONS = [("model_calls", "gateway", "TEXT"), ("model_calls", "maker", "TEXT"),
              ("model_calls", "budget_state", "TEXT")]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, col, typ in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def connect() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    if str(path) not in _initialized:
        conn.executescript(SCHEMA)
        _migrate(conn)
        _initialized.add(str(path))
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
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


def kv_get(k: str) -> str | None:
    row = query_one("SELECT v FROM factory_kv WHERE k=?", (k,))
    return row["v"] if row else None


def kv_set(k: str, v: str) -> None:
    import time
    with tx() as c:
        c.execute("INSERT OR REPLACE INTO factory_kv VALUES (?,?,?)", (k, v, time.time()))
