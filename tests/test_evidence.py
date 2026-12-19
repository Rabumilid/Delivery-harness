"""Evidence generator: files come from events + ledger, and regenerating gives identical output."""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import evidence  # noqa: E402


def _db(p: Path) -> None:
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE stage_runs (id TEXT, run_id TEXT, product_id TEXT, order_id TEXT, stage TEXT, harness TEXT,"
              " provider TEXT, model TEXT, tokens_in INT, tokens_out INT, cost_usd REAL, cost_estimated INT,"
              " model_calls INT, seconds REAL, outcome TEXT, commit_sha TEXT, routing_reason TEXT, input_hash TEXT,"
              " started REAL, ended REAL)")
    c.execute("CREATE TABLE model_calls (id INTEGER, ts TEXT, run_id TEXT, product_id TEXT, stage TEXT, stage_run_id TEXT,"
              " provider TEXT, model TEXT, outcome TEXT, latency_s REAL, tokens_in INT, tokens_out INT, cost_usd REAL,"
              " cost_estimated INT, cache_hit INT, escalated_from TEXT, reason TEXT, gateway TEXT, maker TEXT, budget_state TEXT)")
    c.execute("CREATE TABLE factory_orders (order_id TEXT, kind TEXT)")
    c.execute("INSERT INTO stage_runs VALUES ('L1','r','p1','o1','molding','model','openrouter','m',100,50,0.01,0,1,3.0,"
              "'ok','abc','why','h',1797650000,1797650003)")
    for i, (ts, out) in enumerate([("2026-12-19T01:00:00", "invalid"), ("2026-12-19T03:00:00", "ok")]):
        c.execute("INSERT INTO model_calls VALUES (?,?,'r','p1','mold_writer','L1','openrouter','m',?,2.0,100,50,0.01,0,0,"
                  "NULL,'why','openrouter','deepseek','{}')", (i, ts, out))
    c.execute("INSERT INTO factory_orders VALUES ('o1','new_product')")
    c.commit()
    c.close()


def test_regenerating_gives_identical_files(tmp_path):
    db = tmp_path / "h.db"
    _db(db)
    ev = tmp_path / "events.jsonl"
    ev.write_text("\n".join(json.dumps(e) for e in [
        {"ts": "2026-12-19T01:00:00", "kind": "discovery.ask", "order_id": "o1", "persona": "a", "qid": "a.s0",
         "topic": "t", "new_info": True, "ok": True},
        {"ts": "2026-12-19T02:00:00", "kind": "routing.change", "change": "config", "stage": "mold_writer", "reason": "r"},
        {"ts": "2026-12-19T04:00:00", "kind": "deliver_done", "product_id": "p1", "request_id": "q1", "kind_": "t.c",
         "status": "handled", "version": "1.0.0", "seconds": 0.2},
        {"ts": "2026-12-19T04:01:00", "kind": "release", "order_id": "o1", "action": "new", "version": "1.0.0"}]) + "\n")
    a, b = tmp_path / "a", tmp_path / "b"
    n = evidence.build(a, ev, db)
    evidence.build(b, ev, db)
    files = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(b) for p in b.rglob("*") if p.is_file())
    assert all((a / f).read_bytes() == (b / f).read_bytes() for f in files)
    assert n["stages"] == 1 and n["model_calls"] == 2 and n["routing_changes"] == 1
    res = (a / "RESULTS.md").read_text()
    assert "| molding | 1 | 1 |" in res and "| o1 | new_product |" in res
    assert "0/1" in res and "1/1" in res                     # before/after the routing change
    assert (a / "conversations" / "o1.jsonl").exists() and (a / "deliveries" / "p1.jsonl").exists()
    assert "1.0.0" in (a / "RELEASES.md").read_text()
