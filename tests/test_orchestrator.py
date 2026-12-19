"""S4: orchestrator state machine (persisted, resumable), real-time budgets, build <-> gate loop,
fallback release (best safe version, else the kernel's safe pack), deployer, safe pack."""
import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from harness import config
from harness.factory import db
from harness.factory.orchestrator import Orchestrator, StageResult, load_config, order_row, windows

ROOT = Path(__file__).resolve().parents[1]
WARRANTY = ROOT / "tests" / "fixtures" / "packs" / "warranty"
HALDEN_PROFILE = ROOT / "notes" / "profiles" / "halden-order-1" / "world_profile.json"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    monkeypatch.setattr(config, "VAR_DIR", tmp_path / "var")
    return tmp_path


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def order(oid="o1", kind="new_product"):
    return {"order_id": oid, "product_id": "prod-1", "kind": kind, "run_id": "run-1", "world": {}}


class Fakes:
    """Recording fake stages. gate_plan: list of gate outputs, one per gating call."""

    def __init__(self, clock, gate_plan=None, spend=None):
        self.clock, self.calls, self.deployed, self.feedback = clock, [], [], []
        self.gate_plan = list(gate_plan or [{"verdict": "pass", "safe_ok": True, "pass_rate": 1.0}])
        self.spend = spend or {}

    def stage(self, name):
        async def fn(ctx):
            self.calls.append(name)
            self.clock.t += self.spend.get(name, 1.0)
            if name == "building":
                self.feedback.append(ctx.feedback)
                return StageResult("ok", {"pack_dir": str(WARRANTY), "version": f"1.0.{ctx.iteration}"})
            if name == "gating":
                out = dict(self.gate_plan.pop(0) if len(self.gate_plan) > 1 else self.gate_plan[0])
                out.setdefault("pack_dir", ctx.artifacts.get("pack_dir"))
                out.setdefault("version", ctx.artifacts.get("version"))
                return StageResult("ok", out)
            if name == "deploying":
                pick = ctx.artifacts["release_pack"]
                self.deployed.append(("stage", pick["pack_dir"], pick["version"]))
                return StageResult("ok", {"version": pick["version"]})
            if name == "discovering":
                return StageResult("ok", {"profile_path": "p.json", "real_limit_s": None})
            return StageResult("ok", {f"{name}_done": True})
        return fn

    def all(self, cfg):
        names = set(cfg["new_product"]) | set(cfg["change"])
        return {n: self.stage(n) for n in names}

    async def deploy(self, order, pack_dir, version, **kw):
        self.deployed.append(("fallback", str(pack_dir), version, kw.get("notes", "")))


def make(fakes, clock, **kw):
    cfg = kw.pop("cfg", load_config())
    statuses = []
    o = Orchestrator(fakes.all(cfg), cfg=cfg, clock=clock, deploy=fakes.deploy,
                     status=lambda oid, **f: statuses.append(f), **kw)
    return o, statuses


async def test_happy_path_persists_ledgers_and_maps_states(env):
    clock = Clock()
    f = Fakes(clock)
    orch, statuses = make(f, clock, workroot=env / "w")
    row = await orch.run_order(order())
    assert row["state"] == "live" and row["release_version"] == "1.0.0"
    assert f.calls == ["discovering", "molding", "planning", "examining", "building", "gating", "deploying"]
    assert f.deployed == [("stage", str(WARRANTY), "1.0.0")]
    stages = [r["stage"] for r in db.query("SELECT stage FROM stage_runs ORDER BY rowid")]
    assert stages == f.calls
    assert {s["state"] for s in statuses} <= {"discovering", "building", "testing", "deploying", "live"}
    assert statuses[-1]["state"] == "live" and statuses[-1]["release"] == "1.0.0"
    assert order_row("o1")["state"] == "live"
    again = await orch.run_order(order())                 # finished orders are not re-run
    assert again["state"] == "live" and len(f.calls) == 7


async def test_gate_failure_rebuilds_with_feedback(env):
    clock = Clock()
    f = Fakes(clock, gate_plan=[{"verdict": "fail", "safe_ok": True, "pass_rate": 0.8,
                                 "failed_rules": ["W4"]},
                                {"verdict": "pass", "safe_ok": True, "pass_rate": 1.0}])
    orch, _ = make(f, clock, workroot=env / "w")
    row = await orch.run_order(order())
    assert f.calls.count("building") == 2 and f.calls.count("gating") == 2
    assert f.feedback[0] == {} and f.feedback[1]["failed_rules"] == ["W4"]
    assert row["state"] == "live" and row["release_version"] == "1.0.1"


async def test_never_green_releases_best_safe_version(env):
    clock = Clock()
    f = Fakes(clock, gate_plan=[{"verdict": "fail", "safe_ok": True, "pass_rate": 0.9, "failed_rules": ["A"]},
                                {"verdict": "fail", "safe_ok": False, "pass_rate": 0.95, "failed_rules": ["B"]},
                                {"verdict": "fail", "safe_ok": True, "pass_rate": 0.7, "failed_rules": ["C"]}])
    orch, _ = make(f, clock, workroot=env / "w")
    row = await orch.run_order(order())
    assert row["state"] == "live"
    kind, pack, version, notes = f.deployed[-1]
    assert kind == "fallback" and version == "1.0.0" and "best safe version" in notes
    assert row["artifacts"]["fallback"]["release"] == "best safe version"


async def test_out_of_time_ships_the_safe_pack(env):
    clock = Clock()
    f = Fakes(clock, spend={"building": 10_000})
    made = []

    def safe(ctx):
        made.append(ctx.order_id)
        return env / "safe"
    orch, _ = make(f, clock, workroot=env / "w", safe_pack=safe)
    row = await orch.run_order(order())
    assert made == ["o1"] and "gating" not in f.calls
    assert f.deployed[-1][:3] == ("fallback", str(env / "safe"), "1.0.0")
    assert "build window used up" in row["artifacts"]["fallback"]["reason"]


async def test_stage_timeouts_follow_policy(env):
    clock = Clock()
    f = Fakes(clock)
    cfg = load_config()
    cfg["stages"]["examining"]["max_s"] = 0.05       # on_timeout: continue

    async def slow(ctx):
        ctx.artifacts["checks_written"] = 3             # partial output survives the timeout
        await asyncio.sleep(2)
    stages = f.all(cfg)
    stages["examining"] = slow
    orch = Orchestrator(stages, cfg=cfg, clock=clock, deploy=f.deploy, workroot=env / "w")
    row = await orch.run_order(order())
    assert row["state"] == "live" and "building" in f.calls
    assert row["artifacts"]["checks_written"] == 3

    cfg["stages"]["molding"]["max_s"] = 0.05         # on_timeout: fallback
    stages["molding"] = slow
    orch = Orchestrator(stages, cfg=cfg, clock=clock, deploy=f.deploy, workroot=env / "w",
                        safe_pack=lambda ctx: env / "safe")
    row = await orch.run_order(order("o2"))
    assert row["artifacts"]["fallback"]["release"] == "kernel safe pack"


async def test_resumes_after_a_crash(env):
    clock = Clock()
    f = Fakes(clock)
    stages = f.all(load_config())
    real_build = stages["building"]

    async def crash(ctx):
        raise asyncio.CancelledError()                 # the process dies mid-stage
    stages["building"] = crash
    orch = Orchestrator(stages, clock=clock, deploy=f.deploy, workroot=env / "w")
    with pytest.raises(asyncio.CancelledError):
        await orch.run_order(order())
    assert order_row("o1")["state"] == "building"
    stages["building"] = real_build
    before = list(f.calls)
    row = await Orchestrator(stages, clock=clock, deploy=f.deploy, workroot=env / "w").run_order(order())
    assert row["state"] == "live"
    assert f.calls[len(before):] == ["building", "gating", "deploying"]   # earlier stages not repeated


async def test_budget_stop_and_missing_stage_fall_back(env):
    clock = Clock()
    f = Fakes(clock)
    orch, _ = make(f, clock, workroot=env / "w", safe_pack=lambda ctx: env / "safe",
                   budget_stop=lambda: True)
    row = await orch.run_order(order())
    assert f.calls == [] and "model budget" in row["artifacts"]["fallback"]["reason"]
    stages = f.all(load_config())
    del stages["planning"]
    orch = Orchestrator(stages, clock=clock, deploy=f.deploy, workroot=env / "w",
                        safe_pack=lambda ctx: env / "safe")
    row = await orch.run_order(order("o2"))
    assert "planning is not available" in row["artifacts"]["fallback"]["reason"]


async def test_change_order_plan(env):
    clock = Clock()
    f = Fakes(clock)
    orch, _ = make(f, clock, workroot=env / "w")
    await orch.run_order(order("c1", kind="change"))
    assert f.calls[0] == "molding" and "discovering" not in f.calls


def test_windows_keep_a_margin():
    now = 1000.0
    exp = datetime.fromtimestamp(now + 4000, timezone.utc).isoformat()
    build, release = windows({"world": {"expires_at": exp}}, now, real_limit_s=2000, margin=0.25, now=now)
    assert build == now + 2000 and release == now + 1500
    build, release = windows({"world": {}}, now, real_limit_s=None, margin=0.25, now=now)
    assert build == now + 3600 and release == now + 2700


async def test_safe_pack_from_a_real_profile_hands_off(tmp_path):
    from harness.factory.profile.models import WorldProfile
    from harness.factory.safe_pack import write_safe_pack
    from harness.kernel.fakeworld import FakeWorld
    from harness.kernel.pack import load_pack
    from harness.kernel.runtime import Kernel
    from harness.kernel.state import KernelStore
    prof = WorldProfile.model_validate(json.loads(HALDEN_PROFILE.read_text()))
    pdir = write_safe_pack(tmp_path / "safe", prof)
    pack = load_pack(pdir)
    tools = [{"name": t.name, "inputSchema": t.input_schema} for t in prof.tools]
    assert [i for i in pack.issues(world_tools={t["name"]: t for t in tools}) if not i.startswith("warn:")] == []
    w = FakeWorld(tools, writes={b.tool for b in pack.manifest.bindings.values()})
    k = Kernel(pack, "p", w, KernelStore(tmp_path / "k.db"), log=lambda *a, **kw: None)
    r = await k.deliver("ticket.created", {"ticket_id": "T-1"}, "r1")
    assert r["status"] == "handled" and "person" in r["summary"]
    assert sorted(e["tool"] for e in w.effects) == ["helpdesk_note", "helpdesk_set_status"]
    assert w.effects_for("helpdesk_set_status")[0]["args"]["status"] == "with_person"


async def test_deployer_switches_route_and_releases(env):
    from harness import router
    from harness.factory.deployer import deploy
    calls = []

    async def start(pid, version, **kw):
        return 4567

    async def release(order, tool, args):
        calls.append((tool, args))
        return {"ok": True}
    o = {**order(), "transport": "relay"}
    dep = await deploy(o, WARRANTY, "1.0.0", repo_url="https://github.com/x/y", commit_sha="abc",
                       release_call=release, start=start)
    assert router.get("prod-1")["version"] == "1.0.0" and dep.port == 4567
    tool, args = calls[0]
    assert tool == "mark_build_complete" and args["release"]["repo_url"] == "https://github.com/x/y"
    assert "webhook_url" not in args["release"]                     # relay: never a webhook_url
    await deploy({**o, "kind": "change", "order_id": "c1"}, WARRANTY, "1.1.0", commit_sha="def",
                 release_call=release, start=start)
    assert calls[1][0] == "report_change_live" and calls[1][1]["version"] == "1.1.0"
    assert router.get("prod-1")["version"] == "1.1.0"


@pytest.mark.slow
async def test_kernel_server_process_serves_a_pack(isolated_env, tmp_path):
    """Real process: versions.start with a pack dir runs harness.kernel.server on a fake world."""
    import httpx
    from harness import versions
    tools = json.loads((WARRANTY / "tools.json").read_text())
    fw = tmp_path / "world.json"
    fw.write_text(json.dumps({"tools": tools, "writes": [t["name"] for t in tools if "get" not in t["name"]],
                              "data": {"claims_get_claim": [{"args": {"claim_id": "C1"}, "result": {
                                  "claim_id": "C1", "device_id": "D1", "description": "loud grinding noise",
                                  "created_at": "2026-12-18T09:00:00+00:00"}}],
                                  "devices_get_device": [{"args": {"device_id": "D1"}, "result": {
                                      "device_id": "D1", "purchased_on": "2026-06-01",
                                      "repair_estimate_cents": 18000, "coverage_left_cents": 50000,
                                      "model": "Fridge"}}]}}))
    pack = tmp_path / "pack"
    shutil.copytree(WARRANTY, pack)
    port = await versions.start("prod-k", "1.0.0", pack_dir=pack,
                                extra_env={"APP_FAKE_WORLD": str(fw), "KERNEL_DB": str(tmp_path / "k.db")})
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            h = (await c.get(f"http://127.0.0.1:{port}/health")).json()
            assert h["kernel"] is True and h["version"] == "1.0.0"
            r = (await c.post(f"http://127.0.0.1:{port}/deliver", json={
                "kind": "claim.created", "request_id": "r1", "payload": {"claim_id": "C1"},
                "virtual_now": "2026-12-18T15:00:00+00:00"})).json()
        assert r["status"] == "handled" and r["summary"].startswith("visit booked (W1)")
        assert r["served_by_version"] == "1.0.0"
    finally:
        versions.stop("prod-k", "1.0.0")


async def test_fallback_release_commits_the_pack(env, monkeypatch):
    """mark_build_complete rejects commit_sha 'unknown': a fallback release commits the released
    pack under release/<version>/ and returns that commit's sha (no push with FACTORY_PUSH=0)."""
    import subprocess
    from harness.factory import gitprovider
    from harness.factory.orchestrator import _release_commit
    repo = env / "repo"
    repo.mkdir()
    ident = gitprovider.Identity("bot", "bot@localhost")
    git = ["git", "-C", str(repo), "-c", "user.name=bot", "-c", "user.email=bot@localhost"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "mold.yaml").write_text("version: 1\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    first = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    pack = env / "pack"
    (pack / "pack").mkdir(parents=True)
    (pack / "pack" / "manifest.yaml").write_text("effects: {}\n")
    (pack / "__pycache__").mkdir()
    monkeypatch.setattr(gitprovider, "make_provider", lambda: gitprovider.PlainGitProvider(None, ident))
    monkeypatch.setenv("FACTORY_PUSH", "0")
    row = {"order_id": "o1", "artifacts": {"repo_dir": str(repo), "repo_url": "https://x/r",
                                           "commit_sha": first}}
    url, sha = await _release_commit(row, pack, "1.0.0", "kernel safe pack")
    assert url == "https://x/r" and sha and sha != first
    assert (repo / "release" / "1.0.0" / "pack" / "manifest.yaml").exists()
    assert not (repo / "release" / "1.0.0" / "__pycache__").exists()
    head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert head == sha
    # no repo: the artifacts' values come back unchanged, nothing raised
    assert await _release_commit({"order_id": "o2", "artifacts": {"commit_sha": "abc"}},
                                 pack, "1.0.0", "x") == ("", "abc")


async def test_never_green_releases_best_generated_version_whose_kernel_guards_held(env):
    """D80: highest-scoring version among those whose gate runs kept every kernel guarantee, even when
    an examiner safety check failed; a higher score with a guard violation is never picked."""
    clock = Clock()
    f = Fakes(clock, gate_plan=[
        {"verdict": "fail", "safe_ok": True, "kernel_ok": True, "overall": 0.5, "baseline": 0.2, "pass_rate": 0.5},
        {"verdict": "fail", "safe_ok": False, "kernel_ok": True, "overall": 0.8, "baseline": 0.2, "pass_rate": 0.85},
        {"verdict": "fail", "safe_ok": False, "kernel_ok": False, "overall": 0.95, "baseline": 0.2, "pass_rate": 0.95}])
    orch, _ = make(f, clock, workroot=env / "w")
    row = await orch.run_order(order())
    kind, pack, version, notes = f.deployed[-1]
    assert kind == "fallback" and version == "1.0.1" and "best generated version (80% of checks" in notes
    assert "not all safety checks" in row["artifacts"]["fallback"]["release"]



async def test_generated_version_must_beat_the_safe_pack(env):
    """Rehearsal 23: a kernel-safe 12% version (every delivery rejected) was released."""
    clock = Clock()
    made = []
    f = Fakes(clock, gate_plan=[
        {"verdict": "fail", "safe_ok": False, "kernel_ok": True, "overall": 0.12, "baseline": 0.2, "pass_rate": 0.0},
        {"verdict": "fail", "safe_ok": False, "kernel_ok": True, "overall": 0.6, "baseline": None, "pass_rate": 0.6}])

    def safe(ctx):
        made.append(1)
        return env / "safe"
    orch, _ = make(f, clock, workroot=env / "w", safe_pack=safe)
    await orch.run_order(order())
    assert made and f.deployed[-1][1] == str(env / "safe")        # neither qualifies: the safe pack
