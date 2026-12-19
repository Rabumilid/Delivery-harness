"""Evidence from events.jsonl and the factory DB (S7). Generated, never hand-written; running it twice
on the same inputs gives identical files (sorted, no generation timestamps).

  ledger/stages.jsonl         every stage run: product, order, stage, harness, provider, model,
                              tokens, cost, seconds, outcome, commit, routing reason
  ledger/model_calls.jsonl    every model call: stage, gateway, maker, model, tokens, cost, latency,
                              outcome, cache hit, escalation
  conversations/<order>.jsonl discovery questions per order (persona, question id, topic, new info)
  deliveries/<product>.jsonl  every delivery answer: request id, kind, status, version, seconds
  RELEASES.md                 releases, route switches and fallbacks per product
  RESULTS.md                  cost/time per stage, per order (new vs change), per delivery;
                              routing changes with reason and measured effect (before/after)
  gate/                       copies of gate verdicts and mutation records (--checks DIR ...)

Usage: python scripts/evidence.py [--out DIR] [--product SUBSTR] [--since ISO] [--checks DIR ...]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _events(path: Path, since: str, product: str) -> list[dict[str, Any]]:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if since and str(e.get("ts", "")) < since:
            continue
        if product and not any(product in str(e.get(k) or "") for k in ("product_id", "order_id", "product")):
            if e.get("kind") != "routing.change":
                continue
        out.append(e)
    return out


def _rows(db: Path, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    if not db.exists():
        return []
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, args)]
    except sqlite3.Error:
        return []
    finally:
        c.close()


def _after(v: Any, since: str) -> bool:
    """v (epoch seconds or ISO text) is at or after the ISO time `since`."""
    from datetime import datetime, timezone
    if v is None:
        return False
    if isinstance(v, (int, float)):
        t = datetime.fromisoformat(since if "+" in since[10:] or since.endswith("Z") else since + "+00:00")
        return v >= t.replace(tzinfo=t.tzinfo or timezone.utc).timestamp()
    return str(v) >= since


def _jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True, default=str) + "\n" for r in rows))


def _usd(v: float) -> str:
    return f"${v:.4f}"


def _filter(rows: list[dict[str, Any]], product: str, since: str, ts_key: str) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if product and product not in str(r.get("product_id") or "") + str(r.get("order_id") or ""):
            continue
        if since and r.get(ts_key) is not None and str(r[ts_key]) < since and not isinstance(r[ts_key], float):
            continue
        out.append(r)
    return out


def build(out: Path, events_path: Path, db: Path, product: str = "", since: str = "",
          checks: list[Path] | None = None) -> dict[str, int]:
    ev = _events(events_path, since, product)
    stages = _filter(_rows(db, "SELECT * FROM stage_runs ORDER BY started, id"), product, "", "started")
    calls = _filter(_rows(db, "SELECT * FROM model_calls ORDER BY ts, id"), product, "", "ts")
    kinds = {r["order_id"]: r["kind"] for r in _rows(db, "SELECT order_id, kind FROM factory_orders")}
    if since:
        stages = [s for s in stages if _after(s.get("started"), since)]
        calls = [c for c in calls if _after(c.get("ts"), since)]

    # ---- ledger ---------------------------------------------------------------------------------
    keep_s = ("id", "run_id", "product_id", "order_id", "stage", "harness", "provider", "model", "tokens_in",
              "tokens_out", "cost_usd", "cost_estimated", "model_calls", "seconds", "outcome", "commit_sha",
              "routing_reason", "started", "ended")
    _jsonl(out / "ledger" / "stages.jsonl", [{k: s.get(k) for k in keep_s} for s in stages])
    keep_c = ("id", "ts", "run_id", "product_id", "stage", "stage_run_id", "gateway", "provider", "maker", "model",
              "outcome", "latency_s", "tokens_in", "tokens_out", "cost_usd", "cost_estimated", "cache_hit",
              "escalated_from")
    _jsonl(out / "ledger" / "model_calls.jsonl", [{k: c.get(k) for k in keep_c} for c in calls])

    # ---- conversations ----------------------------------------------------------------------------
    conv: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in ev:
        if e.get("kind") == "discovery.ask" and e.get("order_id"):
            conv[str(e["order_id"])].append({k: e.get(k) for k in ("ts", "persona", "qid", "topic", "new_info", "ok")})
    for oid, rows in sorted(conv.items()):
        _jsonl(out / "conversations" / f"{oid}.jsonl", rows)

    # ---- deliveries -----------------------------------------------------------------------------------
    dl: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in ev:
        if e.get("kind") == "deliver_done":
            dl[str(e.get("product_id") or "unknown")].append(
                {"ts": e.get("ts"), "request_id": e.get("request_id"), "kind": e.get("kind_"),
                 "status": e.get("status"), "version": e.get("version"), "seconds": e.get("seconds")})
    for pid, rows in sorted(dl.items()):
        _jsonl(out / "deliveries" / f"{pid}.jsonl", rows)

    # ---- RELEASES.md ----------------------------------------------------------------------------------
    rel = ["# Releases", "", "Generated by scripts/evidence.py from events.jsonl. One row per release event.", "",
           "| time (UTC) | order / product | event | version | detail |", "|---|---|---|---|---|"]
    for e in ev:
        k = e.get("kind")
        if k == "release":
            rel.append(f"| {e.get('ts', '')[:19]} | {e.get('order_id', '')} | release ({e.get('action', '')}) | "
                       f"{e.get('version', '')} | {str(e.get('notes') or '')[:120]} |")
        elif k == "route_switch":
            rel.append(f"| {e.get('ts', '')[:19]} | {e.get('product_id', '')} | route switch | "
                       f"{e.get('from_version')} → {e.get('to_version')} | port {e.get('port')} |")
        elif k == "factory.fallback":
            rel.append(f"| {e.get('ts', '')[:19]} | {e.get('order_id', '')} | fallback ({e.get('release', '')}) | "
                       f"{e.get('version', '')} | {str(e.get('reason') or '')[:160].replace('|', '/')} |")
    (out / "RELEASES.md").write_text("\n".join(rel) + "\n")

    # ---- RESULTS.md ------------------------------------------------------------------------------------
    res = ["# Results", "", "Generated by scripts/evidence.py from the factory ledger (stage_runs, model_calls) "
           "and events.jsonl. Costs are real USD from the gateway's usage accounting where reported, else "
           "tokens × registry price (marked estimated).", ""]
    res += ["## Cost and time per stage", "", "| stage | runs | ok | seconds (median) | tokens in/out | cost USD | estimated |",
            "|---|---|---|---|---|---|---|"]
    by_stage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in stages:
        by_stage[str(s.get("stage"))].append(s)
    tot = 0.0
    for st, rows in sorted(by_stage.items()):
        cost = sum(float(r.get("cost_usd") or 0) for r in rows)
        tot += cost
        secs = [float(r.get("seconds") or 0) for r in rows]
        res.append(f"| {st} | {len(rows)} | {sum(1 for r in rows if r.get('outcome') == 'ok')} | "
                   f"{statistics.median(secs) if secs else 0:.1f} | {sum(int(r.get('tokens_in') or 0) for r in rows)}/"
                   f"{sum(int(r.get('tokens_out') or 0) for r in rows)} | {_usd(cost)} | "
                   f"{sum(1 for r in rows if r.get('cost_estimated'))} |")
    res += ["", f"Total stage cost: {_usd(tot)}", ""]
    res += ["## Per order (new product vs change order)", "", "| order | kind | stages | seconds | cost USD | final |",
            "|---|---|---|---|---|---|"]
    by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in stages:
        by_order[str(s.get("order_id"))].append(s)
    for oid, rows in sorted(by_order.items()):
        kind = kinds.get(oid) or "?"
        res.append(f"| {oid} | {kind} | {len(rows)} | {sum(float(r.get('seconds') or 0) for r in rows):.0f} | "
                   f"{_usd(sum(float(r.get('cost_usd') or 0) for r in rows))} | {rows[-1].get('stage')}: "
                   f"{rows[-1].get('outcome')} |")
    res += ["", "## Per delivery", "", "| product | deliveries | handled | deferred | rejected | p50 s | max s | cost USD |",
            "|---|---|---|---|---|---|---|---|"]
    for pid, rows in sorted(dl.items()):
        secs = sorted(float(r.get("seconds") or 0) for r in rows)
        st_n = defaultdict(int)
        for r in rows:
            st_n[str(r.get("status"))] += 1
        ex = sum(float(c.get("cost_usd") or 0) for c in calls if c.get("stage") == "extraction"
                 and c.get("product_id") == pid)
        res.append(f"| {pid} | {len(rows)} | {st_n['handled']} | {st_n['deferred']} | {st_n['rejected']} | "
                   f"{secs[len(secs) // 2] if secs else 0:.2f} | {secs[-1] if secs else 0:.2f} | {_usd(ex)} |")
    res += ["", "## Model calls by stage and model", "", "| stage | model | calls | ok | success | latency p50 s | cost USD |",
            "|---|---|---|---|---|---|---|"]
    sm: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for c in calls:
        sm[(str(c.get("stage")), str(c.get("model")))].append(c)
    for (st, mo), rows in sorted(sm.items()):
        ok = sum(1 for r in rows if r.get("outcome") == "ok")
        lat = sorted(float(r.get("latency_s") or 0) for r in rows)
        res.append(f"| {st} | {mo} | {len(rows)} | {ok} | {ok / len(rows):.0%} | {lat[len(lat) // 2]:.1f} | "
                   f"{_usd(sum(float(r.get('cost_usd') or 0) for r in rows))} |")
    res += ["", "## Routing changes with reason and measured effect", "",
            "Effect = the stage's model-call success rate, median latency and cost per call before vs after the change.", "",
            "| time (UTC) | change | stage | reason | before (ok / p50 s / $ per call) | after |", "|---|---|---|---|---|---|"]

    def window(st: str, lo: str, hi: str) -> str:
        rows = [c for c in calls if (not st or c.get("stage") == st) and lo <= str(c.get("ts") or "") < hi]
        if not rows:
            return "no calls"
        ok = sum(1 for r in rows if r.get("outcome") == "ok")
        lat = sorted(float(r.get("latency_s") or 0) for r in rows)
        return f"{ok}/{len(rows)} / {lat[len(lat) // 2]:.1f} / {_usd(sum(float(r.get('cost_usd') or 0) for r in rows) / len(rows))}"
    rc = [e for e in ev if e.get("kind") == "routing.change"]
    for i, e in enumerate(rc):
        t = str(e.get("ts") or "")
        prev = str(rc[i - 1].get("ts")) if i else ""
        nxt = str(rc[i + 1].get("ts")) if i + 1 < len(rc) else "9999"
        st = str(e.get("stage") or "")
        res.append(f"| {t[:19]} | {e.get('change', '')} | {st or 'all'} | {str(e.get('reason') or '')[:140].replace('|', '/')} | "
                   f"{window(st, prev, t)} | {window(st, t, nxt)} |")
    cl = _changelog()
    if cl:
        res += ["", "### Configured routing changelog (config/routing.yaml)", ""] + [f"- {c}" for c in cl]
    (out / "RESULTS.md").write_text("\n".join(res) + "\n")

    # ---- gate + mutation records -------------------------------------------------------------------------
    n_gate = 0
    for cdir in checks or []:
        for f in sorted(Path(cdir).glob("gate/*.json")):
            dst = out / "gate" / Path(cdir).name / f.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dst)
            n_gate += 1
    return {"stages": len(stages), "model_calls": len(calls), "conversations": len(conv),
            "delivery_products": len(dl), "routing_changes": len(rc), "gate_records": n_gate}


def _changelog() -> list[str]:
    try:
        import yaml
        d = yaml.safe_load((ROOT / "config" / "routing.yaml").read_text()) or {}
    except Exception:
        return []
    out = []
    for c in d.get("changelog") or []:
        if isinstance(c, dict):
            out.append(f"{c.get('date') or c.get('at') or ''} {c.get('change') or c.get('what') or ''}: "
                       f"{c.get('reason') or c.get('why') or ''}".strip())
        else:
            out.append(str(c))
    return out


def main() -> int:
    from harness import config
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "evidence"))
    ap.add_argument("--events", default=str(ROOT / "events.jsonl"))
    ap.add_argument("--db", default=str(config.DB_PATH))
    ap.add_argument("--product", default="")
    ap.add_argument("--since", default="")
    ap.add_argument("--checks", nargs="*", default=[])
    a = ap.parse_args()
    n = build(Path(a.out), Path(a.events), Path(a.db), a.product, a.since, [Path(c) for c in a.checks])
    print(json.dumps(n))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
