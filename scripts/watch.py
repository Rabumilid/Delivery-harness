"""Live view of a run (read-only): orders, factory state, last stage runs, spend, deliveries.
Usage: .venv/bin/python scripts/watch.py [seconds between refreshes, default 15; 0 = once]"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness.factory import db  # noqa: E402


def once() -> None:
    q = db.query
    print(time.strftime("== %H:%M:%S UTC", time.gmtime()))
    for r in q("SELECT order_id, kind, state, stage, substr(release_json,1,60) release, substr(note,1,110) note FROM orders ORDER BY created DESC LIMIT 3"):
        print(f"order {r['order_id']} {r['kind']} state={r['state']} stage={r['stage']} release={r['release']} | {r['note']}")
    for r in q("SELECT order_id, state, stage_index, iteration, release_version, substr(note,1,110) note, "
               "CAST(build_deadline - strftime('%s','now') AS INT) left_s FROM factory_orders ORDER BY started DESC LIMIT 2"):
        print(f"factory {r['order_id']} state={r['state']} iter={r['iteration']} release={r['release_version']} "
              f"build left {r['left_s']} s | {r['note']}")
    for r in q("SELECT stage, outcome, ROUND(seconds) s, model_calls n, ROUND(cost_usd,4) usd, model FROM stage_runs "
               "ORDER BY started DESC LIMIT 6"):
        print(f"  stage {r['stage']:<12} {r['outcome']:<8} {r['s']} s  calls {r['n']}  ${r['usd']}  {r['model'] or '-'}")
    run = q("SELECT run_id FROM stage_runs ORDER BY started DESC LIMIT 1")
    if run:
        s = q("SELECT ROUND(SUM(cost_usd),4) usd, COUNT(*) n, SUM(outcome!='ok') bad FROM model_calls WHERE run_id=?",
              (run[0]["run_id"],))[0]
        print(f"  model calls {s['n']} (not ok {s['bad']}), spend ${s['usd']}")
    d = q("SELECT COUNT(*) n, SUM(state='done') done, MAX(updated) last FROM deliveries")[0]
    print(f"deliveries {d['n']} (done {d['done']})")
    for r in q("SELECT kind, version, state, substr(response_json,1,120) resp FROM deliveries ORDER BY created DESC LIMIT 3"):
        print(f"  {r['kind']} v{r['version']} {r['state']} {r['resp']}")


if __name__ == "__main__":
    every = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    while True:
        try:
            once()
        except Exception as e:
            print(f"(watch: {type(e).__name__}: {e})")
        if every <= 0:
            break
        time.sleep(every)
        print()
