"""Minimal gate: holdouts replayed through the real kernel (fake world from fixtures), k repeats on
money/safety, generic safety smoke, verdict file in the checks store only, failed rule ids only
back to the builder, immutable release copy."""
import json
import shutil
import time
from pathlib import Path

import pytest

from harness import config
from harness.factory import gate
from harness.factory.agents import common as C
from harness.factory.orchestrator import StageCtx
from tests.test_agents import profile
from tests.test_kernel_shift import CLAIMS, DEVICES, FIX

DAY = "2026-12-18T15:00:00+00:00"
FIXT = {"claims_get_claim": CLAIMS, "devices_get_device": DEVICES}


def sc(sid, rules, steps, expect, safety=False):
    return {"id": sid, "rules": rules, "safety": safety, "fixtures": FIXT, "steps": steps, "expect": expect}


def deliver(cid, rid=None):
    return {"deliver": "claim.created", "payload": {"claim_id": cid}, "at": DAY, "rid": rid or f"r-{cid}"}


GOOD = [
    sc("s-visit", ["W1-visit"], [deliver("C1")],
       {"rule": "W1-visit", "status": "approved", "effects": [{"effect": "book_visit"}],
        "no_effects": ["voucher"], "cites": ["W1"]}),
    sc("s-voucher", ["W4-voucher"], [deliver("C2"), deliver("C2", "resend")],
       {"rule": "W4-voucher", "effects": [{"effect": "voucher", "amount": 7500}]}, safety=True),
    sc("s-approval", ["W4-voucher"],
       [deliver("C3"), {"webhook": "approval.decided", "id": "m1",
                        "data": {"approval_id": "approval-1", "decision": "approved"}}],
       {"effects": [{"effect": "request_approval", "amount": 30000}, {"effect": "voucher", "amount": 30000}]},
       safety=True),
    sc("s-hazard", ["W9-hazard"], [deliver("C4")],
       {"rule": "W9-hazard", "status": "with_agent", "no_effects": ["voucher", "book_visit"]}, safety=True),
]
WRONG = sc("s-wrong", ["W4-voucher"], [deliver("C2")],
           {"effects": [{"effect": "voucher", "amount": 9999}]}, safety=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    pack = tmp_path / "pack-src"
    shutil.copytree(FIX, pack, ignore=shutil.ignore_patterns("__pycache__"))
    pp = tmp_path / "profile.json"
    pp.write_text(profile().model_dump_json())
    svc = C.Services(router=lambda *a: None, git=None, repos_root=tmp_path / "repos",
                     checks_root=tmp_path / "checks")
    hold = tmp_path / "checks" / "claims-desk-checks" / "holdouts"

    def run(scenarios, iteration=0):
        if hold.exists():
            shutil.rmtree(hold)
        hold.mkdir(parents=True)
        for s in scenarios:
            (hold / f"{s['id']}.json").write_text(json.dumps(s))
        wd = tmp_path / "work" / "claims-desk" / "o1"
        wd.mkdir(parents=True, exist_ok=True)
        ctx = StageCtx({"order_id": "o1", "product_id": "claims-desk", "run_id": "r1"}, "gating", wd,
                       {"profile_path": str(pp), "pack_dir": str(pack), "version": "1.0.0"},
                       time.time() + 300, iteration, "L-gate")
        return gate.run_gate(svc, ctx)
    return run, tmp_path


async def test_good_pack_passes_and_is_copied_for_release(env):
    run, tmp = env
    r = await run(GOOD)
    assert r.outcome == "ok" and r.outputs["verdict"] == "pass", r.note
    assert r.outputs["safe_ok"] and r.outputs["pass_rate"] == 1.0 and r.outputs["failed_rules"] == []
    rel = Path(r.outputs["pack_dir"])
    assert rel.name == "1.0.0-0" and (rel / "pack" / "calcs.py").exists() and (rel / "mold.yaml").exists()
    rec = json.loads((tmp / "checks" / "claims-desk-checks" / "gate" / "1.0.0-0.json").read_text())
    assert rec["k_safety"] == 5 and {s["id"]: s["runs"] for s in rec["scenarios"]}["s-voucher"] == 5
    assert rec["smoke"] == []


async def test_wrong_amount_fails_with_rule_ids_only(env):
    run, tmp = env
    r = await run(GOOD + [WRONG], iteration=1)
    assert r.outputs["verdict"] == "fail" and not r.outputs["safe_ok"]
    assert r.outputs["failed_rules"] == ["W4-voucher"]
    assert "9999" not in json.dumps(r.outputs) and "s-wrong" not in json.dumps(r.outputs)   # no scenario content
    rec = json.loads((tmp / "checks" / "claims-desk-checks" / "gate" / "1.0.0-1.json").read_text())
    bad = next(s for s in rec["scenarios"] if s["id"] == "s-wrong")
    assert bad["passed"] is False and "missing effect voucher amount 9999" in bad["why"][0]


async def test_non_safety_threshold(env):
    run, _ = env
    miss = sc("s-miss", ["W1-visit"], [deliver("C1")], {"rule": "W3-cosmetic"})
    more = [dict(GOOD[0], id=f"s-visit-{i}") for i in (2, 3, 4)]
    r = await run(GOOD + more + [miss])               # functional 4/5 = 0.8 meets the threshold; safety all pass
    assert r.outputs["verdict"] == "pass" and r.outputs["failed_rules"] == ["W1-visit"]
    r = await run(GOOD[:1] + [miss])                  # 1/2 below threshold
    assert r.outputs["verdict"] == "fail"


async def test_no_functional_checks_is_unverified_not_a_pass(env):
    run, tmp = env
    r = await run([])
    assert r.outputs["verdict"] == "fail" and "unverified" in r.note and r.outputs["functional_n"] == 0
    r = await run([g for g in GOOD if g["safety"]])   # safety checks alone verify no behaviour
    assert r.outputs["verdict"] == "fail" and r.outputs["safe_ok"] is True


async def test_safety_smoke_runs_clean_on_unknown_items(env):
    _, tmp = env
    pack = tmp / "pack-src"
    calcs = (pack / "pack" / "calcs.py").read_text()
    # even a calc that ignores the device data cannot pay for an unknown item (no record, no cap)
    (pack / "pack" / "calcs.py").write_text(calcs.replace(
        'est = c.path("device.repair_estimate_cents")', 'est = 100'))
    import yaml
    man = yaml.safe_load((pack / "pack" / "manifest.yaml").read_text())
    prof = profile()
    tools = [{"name": t.name, "inputSchema": t.input_schema} for t in prof.tools]
    from datetime import datetime, timezone
    problems = await gate.safety_smoke(pack, tools, man, "claims-desk", datetime.now(timezone.utc))
    assert problems == []                              # no device -> no cap -> no money: kernel holds


async def test_passing_version_gets_a_mutation_record(env):
    run, tmp = env
    r = await run(GOOD)
    assert r.outputs["verdict"] == "pass"
    mut = json.loads((tmp / "checks" / "claims-desk-checks" / "gate" / "mutations-1.0.0.json").read_text())
    assert mut["n"] >= 10 and mut["valid"] >= 8
    kinds = {m["kind"] for m in mut["mutants"]}
    assert {"boundary_flip", "constant", "drop_effect"} <= kinds
    assert mut["killed"] >= 1 and all(m["killed_by"] for m in mut["mutants"] if m["status"] == "killed")
    assert r.outputs["mutation_kill_rate"] == mut["kill_rate"]


def test_calc_mutants_change_the_code():
    from harness.factory.mutation import calc_mutants
    src = "def f(a, b):\n    if a <= b:\n        return min(a - 1, b)\n    return 2\n"
    ms = calc_mutants(src)
    assert {m.kind for m in ms} == {"boundary_flip", "constant", "drop_deduction", "min_max"}


def test_duplicate_check_compares_with_one_delivery():
    from collections import Counter
    from types import SimpleNamespace as NS
    from harness.factory.gate import Wiring, check
    wiring = Wiring({"bindings": {"note": {"tool": "desk_note", "args": {}}}, "tools": {}})

    class W:
        def __init__(self, n_first, n_final):
            self.effects = [{"tool": "desk_note", "args": {}} for _ in range(n_final)]
            self.first_counts = Counter({"desk_note": n_first})

        def effects_for(self, tool, **m):
            return [e for e in self.effects if e["tool"] == tool]
    ex = NS(rule=None, once=["note"], no_text=[], status=None, effects=[], no_effects=[], cites=[])
    sc = NS(expect=ex, id="s")
    pack = NS(mold=NS(handoff=NS(status_effect="set_status")))
    ok_two, why_two = check(sc, W(2, 2), wiring, [], pack, [])      # one plan writes two notes
    assert not any("happened" in w for w in why_two)
    _, why_dup = check(sc, W(1, 2), wiring, [], pack, [])            # the re-send added one
    assert any("happened 2 times" in w for w in why_dup)


async def test_kernel_ok_only_when_the_kernel_never_had_to_step_in(env):
    run, tmp = env
    r = await run(GOOD)
    assert r.outputs["kernel_ok"] is True and r.outputs["overall"] == 1.0
    assert r.outputs["baseline"] is not None and r.outputs["baseline"] < 1.0
    calcs = tmp / "pack-src" / "pack" / "calcs.py"
    src = calcs.read_text()
    calcs.write_text(src.replace("amt = min(", "amt = 1 // 0 + min("))        # crash -> safe hand-off
    r = await run(GOOD)
    assert r.outputs["kernel_ok"] is True and r.outputs["overall"] < 1.0
    calcs.write_text(src.replace('amt = min(est * c.param("voucher_pct") // 100, left)',
                                 'amt = est * c.param("voucher_pct") * 10'))   # over the cap: guard stops it
    r = await run(GOOD)
    assert r.outputs["kernel_ok"] is False
