"""Offline rehearsal of the whole factory with REAL models: no Sim Hours run, no world calls, no pushes.

    .venv/bin/python scripts/rehearse.py [--profile DIR] [--answers FILE] [--budget USD] [--minutes N]

- world: a saved world profile (default notes/profiles/halden-order-1/world_profile.json);
- people: simulated from a saved conversation (default conversations/halden-order-1.jsonl): each
  question gets that persona's saved answer with the most words in common, else "not my area";
- models: the real router (config/routing.yaml), run budget FACTORY_REHEARSAL (0.40 USD) or --budget;
- repos: local git only under var/rehearsal/ (product repo and checks store kept apart);
- runs the real orchestrator (discover -> mold -> plan -> examine -> build <-> gate); deploying is a
  stub that records what would be released. Prints time, outcome, tokens and cost per stage.
Never prints keys."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def persona_answers(path: Path):
    by: dict[str, list[str]] = {}
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        pid, ans = r.get("persona_id") or r.get("persona"), r.get("answer") or r.get("a")
        if pid and ans:
            by.setdefault(str(pid), []).append(str(ans))

    def words(s: str) -> set[str]:
        return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 3}

    async def ask(pid: str, q: str) -> str:
        await asyncio.sleep(0)
        best, score = None, 0
        for a in by.get(pid, []):
            s = len(words(q) & words(a))
            if s > score:
                best, score = a, s
        return best or "That's not really my area; I don't know."
    return ask


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=str(ROOT / "notes/profiles/halden-order-1/world_profile.json"))
    ap.add_argument("--answers", default=str(ROOT / "conversations/halden-order-1.jsonl"))
    ap.add_argument("--budget", default="")
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--request", default="")
    ap.add_argument("--cache", action="store_true", help="allow cached model answers (default: every call is real)")
    ap.add_argument("--shift", default="", help="shift JSON: run it through the released version afterwards")
    ap.add_argument("--change", default="", help="change-order text file, applied at the shift's change step")
    ap.add_argument("--github", action="store_true",
                    help="product + checks repos made and pushed by the bot (BOT_GITHUB_*), not local only")
    ap.add_argument("--product", default="", help="product id (default rehearsal-<time>)")
    args = ap.parse_args()
    os.environ["FACTORY_REHEARSAL"] = "1"
    os.environ["FACTORY_MODEL_CACHE"] = "1" if args.cache else "0"
    if args.budget:
        os.environ["RUN_BUDGET_USD"] = args.budget

    from harness import config
    from harness.factory import agents, db, gate, run
    from harness.factory.agents.common import Services
    from harness.factory.gitprovider import Identity, PlainGitProvider
    from harness.factory.orchestrator import Orchestrator, StageResult
    from harness.factory.profile.models import WorldProfile

    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    product, order_id, run_id = args.product or f"rehearsal-{stamp}", f"reh-{stamp}", f"rehearsal-{stamp}"
    root = config.VAR_DIR / "rehearsal"
    prof = WorldProfile.model_validate(json.loads(Path(args.profile).read_text()))
    pdir = root / "factory" / product
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "world_profile.json").write_text(Path(args.profile).read_text())

    if args.github:
        from harness.factory.gitprovider import make_provider
        git = make_provider()
    else:
        git = PlainGitProvider(None, Identity("rehearsal-bot", "rehearsal@localhost"))
    agents.configure(Services(router=run.model_router, ask=persona_answers(Path(args.answers)), git=git,
                              repos_root=root / "repos", checks_root=root / "checks", push=bool(args.github)))
    released: dict = {}

    async def deploy_stub(ctx):
        pick = ctx.artifacts.get("release_pack") or {}
        released.update(pick)
        return StageResult("ok", {"version": pick.get("version")}, note=f"(stub) would release {pick}")

    async def fallback_stub(order, pack_dir, version, notes="", **_kw):
        released.update({"fallback": True, "pack_dir": str(pack_dir), "version": version, "notes": notes})

    stages = {**agents.stages(), "gating": gate.gating, "deploying": deploy_stub}
    orch = Orchestrator(stages, workroot=root / "factory", safe_pack=run.safe_pack_from_profile,
                        deploy=fallback_stub)
    order = {"order_id": order_id, "product_id": product, "run_id": run_id, "kind": "new_product",
             "client_name": prof.view.title, "request_text": args.request or prof.view.brief[:3000],
             "world": {"expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                   time.gmtime(time.time() + args.minutes * 60))}}
    t0 = time.time()
    row = await orch.run_order(order)
    took = time.time() - t0

    print(f"\nproduct {product}  state {row.get('state')}  release {row.get('release_version')}  "
          f"{took:.0f} s  note: {row.get('note')}")
    print("\n| stage | outcome | s | calls | tokens in/out | cost USD | model |")
    print("|---|---|---|---|---|---|---|")
    for r in db.query("SELECT stage, outcome, seconds, model_calls, tokens_in, tokens_out, cost_usd,"
                      " cost_estimated, model FROM stage_runs WHERE run_id=? ORDER BY started", (run_id,)):
        print(f"| {r['stage']} | {r['outcome']} | {r['seconds'] or 0:.0f} | {r['model_calls']} | "
              f"{r['tokens_in']}/{r['tokens_out']} | {r['cost_usd'] or 0:.4f}{' est' if r['cost_estimated'] else ''}"
              f" | {r['model'] or '-'} |")
    print("\nmodel calls by outcome:")
    for r in db.query("SELECT stage, model, outcome, COUNT(*) n, ROUND(SUM(latency_s),1) s FROM model_calls"
                      " WHERE run_id=? GROUP BY stage, model, outcome ORDER BY stage", (run_id,)):
        print(f"  {r['stage']:<12} {r['model']:<24} {r['outcome']:<12} x{r['n']}  {r['s']} s")
    repo, checks = root / "repos" / product, root / "checks" / (product + "-checks")
    conv = list((repo / "conversations").glob("*.jsonl"))
    asked = sum(1 for f in conv for line in f.read_text().splitlines() if line.strip())
    personas = {json.loads(line).get("persona") for f in conv for line in f.read_text().splitlines() if line.strip()}
    meta = json.loads((checks / "meta.json").read_text()) if (checks / "meta.json").exists() else {}
    gates = sorted((checks / "gate").glob("*.json"), key=lambda p: p.stat().st_mtime) if (checks / "gate").exists() else []
    last = json.loads(gates[-1].read_text()) if gates else {}
    print(f"\nquestions asked: {asked} (to {len(personas)} personas, scripted answers)")
    print(f"checks written: {meta.get('by_model', meta.get('new', 0))} by model ({meta.get('last_model') or 'none'}, "
          f"{meta.get('batches', '?')} batch calls), {meta.get('by_template', 0)} by template, "
          f"{len(meta.get('dropped') or [])} dropped")
    print(f"gate iterations: {len(gates)}; final: {last.get('verdict', '-')}, functional pass rate "
          f"{last.get('pass_rate', '-')} of {last.get('functional_n', '?')} (threshold {last.get('threshold', '-')}), "
          f"safety {'ok' if last.get('safe_ok') else 'FAILED' if last else '-'}, checks {last.get('checks_n', '?')}")
    for s in [s for s in last.get("scenarios", []) if not s["passed"]][:5]:
        print(f"  FAIL {s['id']}: {'; '.join(s['why'][:3])}")
    print(f"\nrepo:   {root / 'repos' / product}\nchecks: {root / 'checks' / (product + '-checks')}")
    print(f"released: {released or '(nothing)'}")
    if args.shift and released.get("pack_dir"):
        await shift_report(args, orch, order, released, prof, pdir, run_id, product)
    return 0


async def shift_report(args, orch, order, released, prof, pdir, run_id, product) -> None:
    from harness.factory import db
    from harness.factory.shift_sim import run_shift
    shift = json.loads(Path(args.shift).read_text())
    tools = [{"name": t.name, "inputSchema": t.input_schema} for t in prof.tools]
    first = dict(released)

    async def on_change():
        if not args.change:
            return None
        before = dict(released)
        corder = {**order, "order_id": order["order_id"] + "-c1", "kind": "change",
                  "request_text": Path(args.change).read_text()}
        row = await orch.run_order(corder)
        print(f"\nchange order: state {row.get('state')} release {row.get('release_version')} note: {row.get('note')}")
        if released.get("pack_dir") and released != before:
            return Path(released["pack_dir"]), str(released.get("version") or "?")
        return None
    rep = await run_shift(Path(first["pack_dir"]), tools, shift, product, pdir / "shift.db",
                          version=str(first.get("version") or "1.0.0"), on_change=on_change)
    ans = [a for a in rep["answers"] if a["kind"] != "drain"]
    lat = [a["latency_s"] for a in ans]
    print(f"\nSHIFT: {len(ans)} items answered, statuses {rep['statuses']}, max latency "
          f"{max(lat) if lat else 0:.2f} s (budget {rep['budget_s']:.0f} s), over budget "
          f"{sum(1 for a in ans if a.get('over_budget'))}, kernel errors {len(rep['errors'])}")
    print(f"versions: {sorted({a['version'] for a in ans})}; change: {rep['change'] or '-'}")
    print(f"duplicate effects: {len(rep['duplicates'])} {rep['duplicates'][:3] if rep['duplicates'] else ''}")
    ok = sum(1 for c in rep["checks"] if c["ok"])
    print(f"expected outcomes: {ok}/{len(rep['checks'])}")
    for c in rep["checks"]:
        print(f"  {'ok ' if c['ok'] else 'MISS'} {c['label']} (want {c['want']}, got {c['got']})")
    for a in ans:
        print(f"  {a['kind']:<24} {str(a.get('rid')):<10} {a['status']:<9} v{a['version']} {a['latency_s']:.2f}s  {a['summary'][:90]}")
    (pdir / "shift_report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(f"shift report: {pdir / 'shift_report.json'}")
    spent = db.query("SELECT ROUND(SUM(cost_usd),4) c FROM stage_runs WHERE run_id=?", (run_id,))
    print(f"run spend (all stages incl. change): ${(spent[0]['c'] if spent else 0) or 0}")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
