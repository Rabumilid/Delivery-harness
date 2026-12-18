"""Ledger: one row per stage run (stage_runs table). Totals are summed from the model calls that
carry the stage run's id, so the ledger always adds up to the model-call evidence."""
from __future__ import annotations

import time
import uuid

from harness import events
from harness.factory import db


def start(stage: str, *, run_id: str = "", product_id: str = "", order_id: str = "",
          harness: str = "factory", routing_reason: str = "", input_hash: str | None = None) -> str:
    sid = "L" + uuid.uuid4().hex[:10]
    with db.tx() as c:
        c.execute("INSERT INTO stage_runs (id, run_id, product_id, order_id, stage, harness,"
                  " routing_reason, input_hash, started, outcome) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (sid, run_id, product_id, order_id, stage, harness, routing_reason, input_hash,
                   time.time(), "running"))
    events.log("stage.start", stage_run_id=sid, stage=stage, run_id=run_id, product_id=product_id,
               order_id=order_id, harness=harness)
    return sid


def finish(sid: str, outcome: str, *, commit_sha: str | None = None) -> dict:
    agg = db.query_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout,"
        " COALESCE(SUM(cost_usd),0) AS cost, COALESCE(MAX(cost_estimated),0) AS est"
        " FROM model_calls WHERE stage_run_id=?", (sid,))
    last = db.query_one("SELECT provider, model FROM model_calls WHERE stage_run_id=? AND outcome='ok'"
                        " ORDER BY id DESC LIMIT 1", (sid,))
    now = time.time()
    with db.tx() as c:
        c.execute("UPDATE stage_runs SET provider=?, model=?, tokens_in=?, tokens_out=?, cost_usd=?,"
                  " cost_estimated=?, model_calls=?, seconds=?-started, outcome=?, commit_sha=?,"
                  " ended=? WHERE id=?",
                  (last["provider"] if last else None, last["model"] if last else None, agg["tin"],
                   agg["tout"], round(agg["cost"], 6), agg["est"], agg["n"], now, outcome,
                   commit_sha, now, sid))
    row = dict(db.query_one("SELECT * FROM stage_runs WHERE id=?", (sid,)))
    events.log("stage.finish", stage_run_id=sid, stage=row["stage"], outcome=outcome,
               provider=row["provider"], model=row["model"], tok_in=row["tokens_in"],
               tok_out=row["tokens_out"], cost_usd=row["cost_usd"], seconds=round(row["seconds"], 3),
               commit_sha=commit_sha, run_id=row["run_id"], product_id=row["product_id"])
    return row
