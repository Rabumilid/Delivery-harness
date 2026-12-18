"""S5 agents with scripted models only (no network): discovery (intake + interview rules), mold
writer + deterministic critic + generated manifest, deterministic planner with issues, builder loop
(AST checks, unit tests, unsupported stubs), examiner (holdouts in a separate store, maker
separation), and the generated pack running a fake shift through the real kernel."""
import copy
import json
import time
from pathlib import Path

import pytest
import yaml

from harness import config
from harness.factory.agents import builder as B
from harness.factory.agents import common as C
from harness.factory.agents.critic import blocking, critique
from harness.factory.agents.discovery import Interview, build_queue, plan_topics
from harness.factory.agents.examiner import changed_rules, parse_scenarios, run_examining
from harness.factory.agents.manifest_gen import build_manifest
from harness.factory.agents.molding import run_molding
from harness.factory.agents.planner import plan_items, run_planning, template_needs
from harness.factory.agents.discovery import run_discovery
from harness.factory.gitprovider import Identity, PlainGitProvider
from harness.factory.models.providers import ScriptedProvider
from harness.factory.models.registry import ModelSpec, Registry, load_routing
from harness.factory.models.router import ModelRouter
from harness.factory.orchestrator import StageCtx
from harness.factory.profile.classify import classify_all
from harness.factory.profile.models import KindRef, Observation, Persona, ViewInfo, WorldProfile
from harness.factory.profile.schema_map import build_schema_map
from harness.kernel.mold import Mold
from tests.test_kernel_shift import CLAIMS, DEVICES, FIX, TOOLS, WRITES

DAY_ISO = "2026-12-18T15:00:00+00:00"
ROUTING = """
version: 1
critical_stages: [builder, examiner, mold_writer]
budget: {run_usd: 1.0, kill_switch_file: %(ks)s}
stages:
  intake: {chain: [model:sb], timeout_s: 60, reason: t}
  discovery: {chain: [model:sb], timeout_s: 60, reason: t}
  mold_writer: {chain: [model:sb], timeout_s: 60, max_tokens: 6000, reason: t}
  builder: {chain: [model:sb], timeout_s: 60, reason: t}
  examiner: {chain: [model:sb, model:se], exclude_builder_providers: true, timeout_s: 60, reason: t}
changelog:
  - {at: "2026-12-18", change: test, reason: test}
"""


# ------------------------------------------------------------------ world + scripted replies
def profile() -> WorldProfile:
    tools = classify_all(TOOLS)
    obs = [Observation(tool="claims_get_claim", args=c["args"], response=c["result"]) for c in CLAIMS[:3]] + \
        [Observation(tool="devices_get_device", args=d["args"], response=d["result"]) for d in DEVICES[:3]]
    view = ViewInfo(title="Appliance claims desk", brief="Handle warranty claims for appliances.",
                    personas=[Persona(id="mara", title="Head of service", role="head-of-service",
                                      suggested_questions=["What does a good day look like?"]),
                              Persona(id="ken", title="Finance lead", role="finance-lead")],
                    kinds=[KindRef(name="claim.created", channel="delivery"),
                           KindRef(name="approval.decided", channel="webhook"),
                           KindRef(name="visit.completed", channel="webhook"),
                           KindRef(name="schedule.daily_summary", channel="schedule")])
    return WorldProfile(order_id="o1", built_at=DAY_ISO, view=view, tools=tools,
                        schema_map=build_schema_map(obs, tools))


def scripted_mold() -> dict:
    m = yaml.safe_load((FIX / "mold.yaml").read_text())
    m["personas"] = [{"id": "mara", "role": "head-of-service", "owns": ["rules", "handoff", "reports"]},
                     {"id": "ken", "role": "finance-lead", "owns": ["limits", "approvals"]}]
    m["effects"]["note"]["role"] = "action.add"                     # roles as the classifier names them
    m["effects"]["voucher"]["role"] = "money.issue"
    m["effects"]["request_approval"]["role"] = "approval.request"
    m["delivery_kinds"][0]["gather"][1]["role"] = "lookup.devices_device"
    m["schedule_jobs"][0].update({"templates": ["daily_summary"], "effect": "post_summary"})
    return {"mold": m, "bind": {"book_visit": {"device_id": "$snap.device.device_id"},
                                "post_summary": {"channel": "ops-daily"}},
            "caps": {"voucher": "device.coverage_left_cents"}}


CALC_CODE = '''def voucher(c):
    est = c.path("device.repair_estimate_cents")
    left = c.path("device.coverage_left_cents")
    amt = min(est * c.param("voucher_pct") // 100, left)
    return {"lines": [{"line": c.path("device.device_id"), "amount": amt, "name": c.path("device.model")}],
            "total": amt, "cite": ["W4", "W6"] if amt == left else ["W4"]}
'''
CALC_TESTS = '''from harness.kernel.testing import calc_view
from pack.src.calc_voucher import voucher


def dev(est, left):
    return {"device": {"device_id": "D1", "repair_estimate_cents": est, "coverage_left_cents": left,
                       "model": "Fridge"}}


def test_half_of_estimate():
    assert voucher(calc_view(snapshot=dev(18000, 50000), params={"voucher_pct": 50}))["total"] == 9000


def test_capped_by_coverage():
    r = voucher(calc_view(snapshot=dev(8000, 3000), params={"voucher_pct": 50}))
    assert r["total"] == 3000 and r["cite"] == ["W4", "W6"]
'''
JOB_CODE = '''def daily_summary(view):
    rows = view.history
    def n_status(s):
        return sum(1 for r in rows if r["status"] == s)
    vouchers = sum(r["money"].get("voucher", 0) for r in rows)
    body = view.render("daily_summary", date=view.period, n=len(rows), approved=n_status("approved"),
                       declined=n_status("declined"), to_person=n_status("with_agent"), vouchers=vouchers)
    return {"effects": [{"effect": "post_summary", "args": {"body": body}}],
            "summary": f"daily summary {view.period}: {len(rows)} claims"}
'''
JOB_TESTS = '''from harness.kernel.testing import job_view
from pack.src.job_daily_summary import daily_summary


def test_counts():
    v = job_view(history=[{"status": "approved", "money": {"voucher": 900}}, {"status": "declined", "money": {}}],
                 templates={"daily_summary": "{date} {n} {approved} {declined} {to_person} {vouchers:money}"},
                 period="2026-12-18")
    out = daily_summary(v)
    assert out["effects"][0]["effect"] == "post_summary"
    assert out["effects"][0]["args"]["body"] == "2026-12-18 2 1 1 0 $9.00"
'''


def builder_script(fail_calc: bool = False):
    def reply(messages):
        text = messages[-1]["content"]
        if "ITEM: implement calc voucher" in text:
            if fail_calc:
                return {"code": CALC_CODE, "tests": CALC_TESTS.replace("== 9000", "== 1")}
            return {"code": CALC_CODE, "tests": CALC_TESTS}
        if "ITEM: implement handler daily_summary" in text:
            return {"code": JOB_CODE, "tests": JOB_TESTS}
        if "TEMPLATES:" in text:
            return {"templates": yaml.safe_load((FIX / "pack" / "templates.yaml").read_text())}
        return {}
    return reply


SCENARIOS = {"scenarios": [
    {"id": "s-visit-1", "rules": ["W1-visit"], "fixtures": {
        "claims_get_claim": [CLAIMS[0]], "devices_get_device": [DEVICES[0]]},
     "steps": [{"deliver": "claim.created", "payload": {"claim_id": "C1"}, "at": DAY_ISO, "rid": "a"}],
     "expect": {"rule": "W1-visit", "status": "approved", "effects": [{"effect": "book_visit"}],
                "no_effects": ["voucher"], "cites": ["W1"]}},
    {"id": "s-bad", "rules": ["W1-visit"], "steps": [{"deliver": "no.such.kind"}]},
]}
ROW_W1 = {"rows": [{"id": "1", "set": {"device.purchased_on": "2026-06-01", "device.device_id": "D1",
                                       "claim.device_id": "D1"},
                    "text": "My fridge makes a loud grinding noise since Monday.", "at": DAY_ISO,
                    "status": "approved", "fx": [{"e": "book_visit"}], "no": ["voucher"], "cite": ["W1"]},
                   {"id": "2", "set": {"nosuch.path": 1}, "text": "x"}]}    # unknown alias: dropped


def examiner_script(messages):
    """Rows for W1-visit only; every other rule gets nothing usable (-> template fallback)."""
    return ROW_W1 if "FOR RULE W1-visit." in messages[-1]["content"] else {"rows": []}


INTAKE = {"sum": "Handle appliance warranty claims.", "reqs": [{"id": "Q1", "t": "decide claims"}],
          "unk": [], "own": {"mara": ["rules", "handoff", "reports"], "ken": ["limits", "approvals"]},
          "qs": [{"p": "mara", "t": "rules", "q": "How do you decide a claim today?"}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    for k in ("RUN_BUDGET_USD", "SIMHOURS_BUDGET_USD", "FACTORY_BUDGET_TOKENS", "OPENROUTER_WEEKLY_BUDGET_USD"):
        monkeypatch.setenv(k, "")
    rp = tmp_path / "routing.yaml"
    rp.write_text(ROUTING % {"ks": tmp_path / "OFF"})
    reg = Registry({"sb": ModelSpec(id="sb", provider="gw1", api="scripted", model="acme/coder", tiers=["high"],
                                    price_in=0.0, price_out=0.0, rpm=6000),
                    "se": ModelSpec(id="se", provider="gw2", api="scripted", model="other/tester", tiers=["high"],
                                    price_in=0.0, price_out=0.0, rpm=6000)})

    def make(script, asks=None):
        sp = ScriptedProvider(script)
        router = ModelRouter(reg, load_routing(rp), {"scripted": sp}, run_id="r1", product_id="claims-desk")
        answers = asks or {}

        async def ask(pid, q):
            return answers.get((pid, q), f"{pid} answer {len(q)} about {q[:20]} with 30 days limit")
        svc = C.Services(router=lambda run_id, pid: router, git=PlainGitProvider(None, Identity("bot", "bot@localhost")),
                         ask=ask, repos_root=tmp_path / "repos", checks_root=tmp_path / "checks",
                         builder_iterations=3, test_timeout_s=60)
        return svc, sp

    def ctx(stage, artifacts, kind="new_product"):
        order = {"order_id": "o1", "product_id": "claims-desk", "run_id": "r1", "client_name": "Fernhill",
                 "request_text": "Decide appliance warranty claims.", "kind": kind}
        wd = tmp_path / "work" / "claims-desk" / "o1"
        wd.mkdir(parents=True, exist_ok=True)
        return StageCtx(order, stage, wd, artifacts, time.time() + 600, 0, f"L-{stage}")
    pp = tmp_path / "profile.json"
    pp.write_text(profile().model_dump_json())
    return make, ctx, tmp_path, pp


# ------------------------------------------------------------------ unit: builder checks
def test_check_code_rejects_io_and_dynamic_code():
    ok = "import math\n\ndef f(c):\n    return math.floor(c.param('x'))\n"
    assert B.check_code(ok, "f", B.CODE_IMPORTS) == []
    for bad in ("import os\ndef f(c):\n    return 1\n", "def f(c):\n    return open('x').read()\n",
                "def f(c):\n    return eval('1')\n", "def f(c):\n    return c.__class__\n",
                "def g(c):\n    return 1\n", "def f(c) return 1"):
        assert B.check_code(bad, "f", B.CODE_IMPORTS), bad
    t = "from harness.kernel.testing import calc_view\nfrom pack.src.calc_f import f\ndef test_a():\n    assert f\n"
    assert B.check_code(t, "", B.TEST_IMPORTS, need_fn=False) == []


def test_check_templates_placeholders():
    needs = {"r": {"kind": "reply", "vars": {"cites", "days"}}, "j": {"kind": "job", "vars": None}}
    assert B.check_templates({"r": "Day {days} ({cites})", "j": "{anything:money}"}, needs) == []
    issues = B.check_templates({"r": "{nope} {days:>5}"}, needs)
    assert any("missing" in i for i in issues) and any("nope" in i for i in issues) and any(":>5" in i for i in issues)


# ------------------------------------------------------------------ unit: discovery rules
def test_topics_owned_and_required_topics_covered():
    own = plan_topics(profile(), None)
    assert "limits" in own["ken"] and "approvals" in own["ken"]
    assert "reports" in own["mara"] and "handoff" in own["mara"]       # schedule kind -> reports owned


async def test_interview_stops_on_repeats_reroutes_and_resumes(tmp_path):
    prof = profile()
    own = {"mara": ["rules", "limits"], "ken": ["limits"]}
    q = build_queue(prof, own, {("mara", "rules"): "How do you decide?"})
    calls = []

    same = "We check the warranty days 365 and the fault type, then book a visit."

    async def ask(pid, question):
        calls.append((pid, question))
        if question == "How do you decide?" or (pid == "mara" and question.startswith("What exceptions")):
            return same                                                # the follow-up repeats it
        if pid == "mara" and question.startswith("What amounts"):
            return "Not my area, ask finance."
        return f"{pid}: answer {len(calls)} with {len(calls) * 1000} cents"
    log = tmp_path / "conv.jsonl"
    iv = Interview(ask, log, "o1", budget=45, deadline=time.time() + 60)
    await iv.run(q, own)
    qids = [r["qid"] for r in iv.done.values()]
    assert "mara.rules.1" in qids and "mara.rules.2" not in qids     # repeat closed the topic
    assert "ken.limits.r" in qids and "mara.limits.1" not in qids     # off-topic: rerouted, no follow-ups
    assert all(r["persona"] == r["qid"].split(".")[0] for r in iv.done.values())
    n = len(calls)
    iv2 = Interview(ask, log, "o1", budget=45, deadline=time.time() + 60)
    await iv2.run(q, own)
    assert len(calls) == n                                             # resumed: nothing asked twice
    iv3 = Interview(ask, tmp_path / "c3.jsonl", "o1", budget=2, deadline=time.time() + 60)
    await iv3.run(q, own)
    assert len(iv3.done) == 2 and "budget" in iv3.stopped


# ------------------------------------------------------------------ unit: manifest + critic + planner
def test_generated_manifest_and_critic_on_a_good_mold():
    prof, d = profile(), scripted_mold()
    m = Mold.model_validate(d["mold"])
    man, mi = build_manifest(m, prof, d["bind"], d["caps"])
    assert mi == []
    assert man["bindings"]["set_status"]["args"] == {"claim_id": "$entity", "status": "$status"}
    assert man["bindings"]["voucher"]["cap"] == "device.coverage_left_cents"
    assert man["bindings"]["voucher"]["args"]["idempotency_key"] == "$idem"
    assert man["tools"]["approvals_request"]["money"] is False           # asking moves no money
    assert man["bindings"]["request_approval"]["args"]["reason"] == "$subject"
    assert man["reads"]["lookup.claim"] == {"tool": "claims_get_claim", "expect": "object"}
    mold, issues = critique(d["mold"], prof, man, mi)
    assert mold is not None and blocking(issues) == []


def test_critic_catches_missing_cap_unknown_status_and_unhandled_kind():
    prof, d = profile(), scripted_mold()
    bad = copy.deepcopy(d["mold"])
    bad["rules"][1]["then"][1]["status"] = "pending_customer"
    bad["schedule_jobs"] = []
    m = Mold.model_validate(bad)
    man, mi = build_manifest(m, prof, d["bind"], {})
    _, issues = critique(bad, prof, man, mi)
    text = "\n".join(blocking(issues))
    assert "caps.voucher" in text and "pending_customer" in text and "schedule.daily_summary" in text


def test_planner_items_and_change_detection():
    d = scripted_mold()
    m1 = Mold.model_validate(d["mold"])
    i1 = {i["id"]: i for i in plan_items(m1)}
    assert set(i1) == {"calc:voucher", "templates", "job:daily_summary"}
    assert i1["calc:voucher"]["rules"] == ["W4-voucher"]
    m2d = copy.deepcopy(d["mold"])
    m2d["params"][1]["value"] = 60                                     # data-only change
    i2 = {i["id"]: i for i in plan_items(Mold.model_validate(m2d))}
    assert i2["calc:voucher"]["hash"] == i1["calc:voucher"]["hash"]
    m2d["calcs"][0]["spec"] += " Round down."
    i3 = {i["id"]: i for i in plan_items(Mold.model_validate(m2d))}
    assert i3["calc:voucher"]["hash"] != i1["calc:voucher"]["hash"]
    assert i3["job:daily_summary"]["hash"] == i1["job:daily_summary"]["hash"]
    assert changed_rules(m1, Mold.model_validate(m2d)) >= {"W4-voucher"}
    assert template_needs(m1)["handoff_note"]["vars"] == {"reason"}


def test_examiner_drops_invalid_scenarios():
    m = Mold.model_validate(scripted_mold()["mold"])
    good, dropped = parse_scenarios(SCENARIOS, m, {"claims_get_claim", "devices_get_device"})
    assert [s.id for s in good] == ["s-visit-1"] and dropped[0]["id"] == "s-bad"


# ------------------------------------------------------------------ end to end (scripted models)
async def _pipeline(make, ctx, pp, fail_calc=False):
    svc, sp = make({"intake": [INTAKE], "mold_writer": [scripted_mold()], "builder": builder_script(fail_calc),
                    "examiner": examiner_script})
    art = {"profile_path": str(pp)}
    results = {}
    for name, fn in (("discovering", run_discovery), ("molding", run_molding), ("planning", run_planning),
                     ("examining", run_examining), ("building", run_building_wrap)):
        c = ctx(name, art)
        r = await fn(svc, c)
        art.update(c.artifacts)
        art.update(r.outputs)
        results[name] = r
        assert r.outcome == "ok", (name, r.note)
    return svc, sp, art, results


async def run_building_wrap(svc, ctx):
    return await B.run_building(svc, ctx)


@pytest.mark.slow
async def test_scripted_pipeline_builds_a_working_pack(env):
    from harness.kernel.fakeworld import FakeWorld, counter
    from harness.kernel.pack import load_pack
    from harness.kernel.runtime import Kernel
    from harness.kernel.state import KernelStore
    make, ctx, tmp, pp = env
    svc, sp, art, res = await _pipeline(make, ctx, pp)
    repo = Path(art["repo_dir"])
    checks = Path(art["checks_dir"])
    assert not str(checks).startswith(str(repo))                       # separate store
    assert (repo / "mold.yaml").exists() and (repo / "pack" / "manifest.yaml").exists()
    assert (repo / "conversations" / "o1.jsonl").exists() and (repo / "requirements" / "requirements.md").exists()
    issues = json.loads((repo / "plan" / "issues.json").read_text())
    assert len(issues) == 3                                            # one per plan item, local issues
    hd = checks / "holdouts"
    assert (hd / "s-W1-visit-1.json").exists() and not (hd / "s-W1-visit-2.json").exists()
    assert (hd / "d-W1-visit-1-dup.json").exists() and (hd / "d-W1-visit-1-inj.json").exists()
    by = json.loads((hd / "s-W1-visit-1.json").read_text())["_by"]
    assert by["maker"] == "other"                                      # examiner maker != builder maker
    builder_text = "".join(m["content"] for st, msgs in sp.calls if st == "builder" for m in msgs)
    assert "s-W1-visit" not in builder_text and "claims_get_claim" not in builder_text   # no holdouts seen
    log = __import__("subprocess").run(["git", "log", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout
    assert "stage building" in log and "Refs #" in log and "stage molding" in log
    plan = json.loads((repo / "plan" / "plan.json").read_text())
    assert {i["id"]: i["status"] for i in plan["items"]} == {"calc:voucher": "built", "templates": "built",
                                                            "job:daily_summary": "built"}
    # the generated pack runs a shift through the real kernel
    world = FakeWorld(TOOLS, {"claims_get_claim": CLAIMS, "devices_get_device": DEVICES,
                              "approvals_request": counter("approval")}, writes=WRITES)
    k = Kernel(load_pack(repo), "claims-desk", world, KernelStore(tmp / "k.db"), log=lambda *a, **f: None)
    from datetime import datetime, timezone
    day = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
    r = await k.deliver("claim.created", {"claim_id": "C1"}, "r1", now=day)
    assert r["status"] == "handled" and world.effects_for("visits_book_visit", claim_id="C1")
    r = await k.deliver("claim.created", {"claim_id": "C2"}, "r2", now=day)
    assert [e["args"]["amount_cents"] for e in world.effects_for("vouchers_issue", claim_id="C2")] == [7500]
    j = await k.deliver("schedule.daily_summary", {}, "j1", now=day)
    assert world.effects_for("chat_post_message")
    # the gate replays the examiner's holdout through the kernel, tags and copies the release
    from harness.factory import gate
    g = await gate.run_gate(svc, ctx("gating", art))
    assert g.outputs["verdict"] == "pass" and g.outputs["pass_rate"] == 1.0, g.note
    tags = __import__("subprocess").run(["git", "tag"], cwd=repo, capture_output=True, text=True).stdout
    assert "v1.0.0" in tags and Path(g.outputs["pack_dir"]).name == "1.0.0-0"


@pytest.mark.slow
async def test_failing_calc_becomes_unsupported_and_hands_off(env):
    from harness.kernel.fakeworld import FakeWorld, counter
    from harness.kernel.pack import load_pack
    from harness.kernel.runtime import Kernel
    from harness.kernel.state import KernelStore
    make, ctx, tmp, pp = env
    svc, sp, art, res = await _pipeline(make, ctx, pp, fail_calc=True)
    repo = Path(art["repo_dir"])
    plan = {i["id"]: i for i in json.loads((repo / "plan" / "plan.json").read_text())["items"]}
    assert plan["calc:voucher"]["status"] == "unsupported" and "unsupported" in res["building"].note
    assert not (repo / "tests" / "test_calc_voucher.py").exists()
    world = FakeWorld(TOOLS, {"claims_get_claim": CLAIMS, "devices_get_device": DEVICES,
                              "approvals_request": counter("approval")}, writes=WRITES)
    k = Kernel(load_pack(repo), "claims-desk", world, KernelStore(tmp / "k.db"), log=lambda *a, **f: None)
    from datetime import datetime, timezone
    await k.deliver("claim.created", {"claim_id": "C2"}, "r2",
                    now=datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc))
    assert world.effects_for("vouchers_issue") == []                   # no money from an unsupported calc
    assert "with_agent" in [e["args"]["status"] for e in world.effects_for("claims_set_status", claim_id="C2")]
