"""Kernel state in SQLite (WAL): request dedupe, per-entity decision memo, effect log keyed by
business idempotency key, pending approvals (+ decisions that arrived early), webhook inbox,
retry queue, extraction cache. Everything is keyed by product so products can share one file."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists k_requests(product text, request_id text, response text, at real,
  primary key(product, request_id));
create table if not exists k_memo(product text, entity text, kind text, state text, status text,
  summary text, plan text, policy_version text, rule_id text, vtime text, at real,
  primary key(product, entity));
create table if not exists k_effects(product text, key text, tool text, args text, result text,
  at real, primary key(product, key));
create table if not exists k_approvals(product text, approval_id text, entity text, plan text,
  snapshot text, state text, at real, primary key(product, approval_id));
create table if not exists k_early(product text, approval_id text, decision text, at real,
  primary key(product, approval_id));
create table if not exists k_inbox(product text, msg_id text, at real, primary key(product, msg_id));
create table if not exists k_retry(product text, entity text, kind text, payload text, attempts int,
  next_at real, last_error text, state text, primary key(product, entity));
create table if not exists k_facts(key text primary key, facts text);
"""


class KernelStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("pragma journal_mode=wal")
            self._db.execute("pragma busy_timeout=5000")
            self._db.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db.execute(sql, args))

    # requests ------------------------------------------------------------------------------
    def request_get(self, product: str, rid: str) -> dict | None:
        r = self._q("select response from k_requests where product=? and request_id=?", (product, rid))
        return json.loads(r[0]["response"]) if r else None

    def request_put(self, product: str, rid: str, response: dict) -> None:
        self._q("insert or ignore into k_requests values(?,?,?,?)",
                (product, rid, json.dumps(response), time.time()))

    # memo ----------------------------------------------------------------------------------
    def memo_get(self, product: str, entity: str) -> dict | None:
        r = self._q("select * from k_memo where product=? and entity=?", (product, entity))
        if not r:
            return None
        d = dict(r[0])
        d["plan"] = json.loads(d["plan"]) if d["plan"] else None
        return d

    def memo_put(self, product: str, entity: str, *, kind: str, state: str, status: str,
                 summary: str, plan: dict | None = None, policy_version: str = "",
                 rule_id: str = "", vtime: str = "") -> None:
        self._q("insert or replace into k_memo values(?,?,?,?,?,?,?,?,?,?,?)",
                (product, entity, kind, state, status, summary[:2000],
                 json.dumps(plan) if plan is not None else None, policy_version, rule_id, vtime,
                 time.time()))

    def memos(self, product: str, since_vtime: str = "", until_vtime: str = "") -> list[dict]:
        rows = self._q("select * from k_memo where product=? and kind not like 'schedule.%' "
                       "order by vtime, entity", (product,))
        out = []
        for r in rows:
            d = dict(r)
            if since_vtime and (d["vtime"] or "") < since_vtime:
                continue
            if until_vtime and (d["vtime"] or "") >= until_vtime:
                continue
            d["plan"] = json.loads(d["plan"]) if d["plan"] else None
            out.append(d)
        return out

    # effects -------------------------------------------------------------------------------
    def effect_get(self, product: str, key: str) -> dict | None:
        r = self._q("select * from k_effects where product=? and key=?", (product, key))
        if not r:
            return None
        d = dict(r[0])
        d["args"], d["result"] = json.loads(d["args"]), json.loads(d["result"] or "null")
        return d

    def effect_put(self, product: str, key: str, tool: str, args: dict, result: Any) -> None:
        self._q("insert or ignore into k_effects values(?,?,?,?,?,?)",
                (product, key, tool, json.dumps(args), json.dumps(result, default=str), time.time()))

    def effects(self, product: str) -> list[dict]:
        return [dict(r) for r in self._q("select * from k_effects where product=? order by at",
                                         (product,))]

    # approvals -----------------------------------------------------------------------------
    def approval_put(self, product: str, aid: str, entity: str, plan: dict, snapshot: dict) -> None:
        self._q("insert or ignore into k_approvals values(?,?,?,?,?,?,?)",
                (product, aid, entity, json.dumps(plan), json.dumps(snapshot, default=str),
                 "pending", time.time()))

    def approval_get(self, product: str, aid: str) -> dict | None:
        r = self._q("select * from k_approvals where product=? and approval_id=?", (product, aid))
        if not r:
            return None
        d = dict(r[0])
        d["plan"], d["snapshot"] = json.loads(d["plan"]), json.loads(d["snapshot"])
        return d

    def approval_claim(self, product: str, aid: str, state: str) -> bool:
        """pending -> state, exactly once (a second webhook for the same approval gets False)."""
        with self._lock:
            cur = self._db.execute("update k_approvals set state=? where product=? and approval_id=? "
                                   "and state='pending'", (state, product, aid))
            return cur.rowcount == 1

    def early_put(self, product: str, aid: str, decision: str) -> None:
        self._q("insert or ignore into k_early values(?,?,?,?)", (product, aid, decision, time.time()))

    def early_pop(self, product: str, aid: str) -> str | None:
        r = self._q("select decision from k_early where product=? and approval_id=?", (product, aid))
        if not r:
            return None
        self._q("delete from k_early where product=? and approval_id=?", (product, aid))
        return r[0]["decision"]

    # inbox ---------------------------------------------------------------------------------
    def inbox_add(self, product: str, msg_id: str) -> bool:
        """True the first time an id is seen."""
        with self._lock:
            cur = self._db.execute("insert or ignore into k_inbox values(?,?,?)",
                                   (product, msg_id, time.time()))
            return cur.rowcount == 1

    # retry queue ---------------------------------------------------------------------------
    def retry_put(self, product: str, entity: str, kind: str, payload: dict, next_at: float,
                  error: str, vnow: str = "") -> int:
        r = self._q("select attempts from k_retry where product=? and entity=?", (product, entity))
        attempts = r[0]["attempts"] if r else 0
        body = json.dumps({"payload": payload, "now": vnow})
        self._q("insert or replace into k_retry values(?,?,?,?,?,?,?,?)",
                (product, entity, kind, body, attempts, next_at, error[:500], "queued"))
        return attempts

    def retry_due(self, product: str, now_ts: float) -> list[dict]:
        rows = self._q("select * from k_retry where product=? and state='queued' and next_at<=? "
                       "order by next_at", (product, now_ts))
        out = []
        for r in rows:
            d = dict(r)
            d.update(json.loads(d.pop("payload")))
            out.append(d)
        return out

    def retry_bump(self, product: str, entity: str) -> int:
        self._q("update k_retry set attempts=attempts+1 where product=? and entity=?", (product, entity))
        r = self._q("select attempts from k_retry where product=? and entity=?", (product, entity))
        return r[0]["attempts"] if r else 0

    def retry_done(self, product: str, entity: str, state: str = "done") -> None:
        self._q("update k_retry set state=? where product=? and entity=?", (state, product, entity))

    def retry_rows(self, product: str) -> list[dict]:
        return [dict(r) for r in self._q("select * from k_retry where product=?", (product,))]

    # extraction cache ----------------------------------------------------------------------
    def facts_get(self, key: str) -> dict | None:
        r = self._q("select facts from k_facts where key=?", (key,))
        return json.loads(r[0]["facts"]) if r else None

    def facts_put(self, key: str, facts: dict) -> None:
        self._q("insert or ignore into k_facts values(?,?)", (key, json.dumps(facts, sort_keys=True)))
