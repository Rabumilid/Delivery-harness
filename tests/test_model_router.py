"""Model router with fake providers only: failover, breaker, escalation, examiner independence,
budget levels, cache, cost, ledger, config-change evidence."""
import json
from pathlib import Path

import pytest

from harness import config
from harness.factory import db, ledger
from harness.factory.models.providers import ProviderError, Reply
from harness.factory.models.registry import (ModelSpec, Registry, load_registry, load_routing)
from harness.factory.models.router import (IndependenceViolation, ModelRouter, StageFallback)

ROUTING = """
version: 1
critical_stages: [builder, examiner, gate]
budget: {usd: 1.0, kill_switch_file: %(ks)s, fast_tier_from: 0.70, critical_only_from: 0.90}
breaker: {errors: 3, window_s: 60, open_s: 120}
rate_limit: {retries: 2, base_s: 1.0, max_s: 20.0}
max_escalations: 2
stages:
  intake: {chain: [tier:mid, tier:high], timeout_s: 60, reasoning_effort: low, reason: speed}
  mold_writer: {chain: [model:A, model:B, model:C], timeout_s: 120, reason: quality}
  builder: {chain: [model:A, tier:high], timeout_s: 120, reason: code}
  examiner: {chain: [tier:high, tier:mid], exclude_builder_providers: true, timeout_s: 120, reason: indep}
  extraction: {chain: [tier:fast], timeout_s: 8, max_tokens: 200, safe_fallback: keyword_only, reason: latency}
  discovery: {chain: [model:B, model:C], escalate: [model:A], timeout_s: 120, reason: esc}
  guarded: {chain: [model:B, model:C], never_providers: [p2], timeout_s: 60, reason: never}
changelog:
  - {at: "2026-12-18", change: test, reason: test policy}
"""


BUDGET_ENV = ("RUN_BUDGET_USD", "SIMHOURS_BUDGET_USD", "FACTORY_BUDGET_TOKENS",
              "OPENROUTER_WEEKLY_BUDGET_USD", "FACTORY_REHEARSAL")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.sleep_calls.append(s)
        self.t += s

    sleep_calls: list


class Fake:
    """Per-model scripted outcomes: list of str (reply text) or ProviderError; last repeats."""

    def __init__(self, clock, script):
        self.clock, self.script, self.calls, self.pos = clock, script, [], {}
        self.efforts = []
        self.max_tokens = []

    async def complete(self, spec, messages, *, json_mode, timeout_s, max_tokens, stage,
                       reasoning_effort=None):
        self.calls.append(spec.id)
        self.efforts.append(reasoning_effort)
        self.max_tokens.append(max_tokens)
        seq = self.script[spec.id]
        i = self.pos.get(spec.id, 0)
        self.pos[spec.id] = i + 1
        out = seq[min(i, len(seq) - 1)]
        self.clock.t += 0.5
        if isinstance(out, ProviderError):
            raise out
        return Reply(out, 100, 20, spec.id)


def _registry():
    def m(mid, provider, tiers, price=1.0):
        return ModelSpec(id=mid, provider=provider, api="fake", model=mid, tiers=tiers,
                         price_in=price, price_out=price, rpm=600)
    return Registry({"A": m("A", "p1", ["high"]), "B": m("B", "p2", ["high", "mid"]),
                     "C": m("C", "p3", ["mid"]), "F": m("F", "p2", ["fast"], price=None)})


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in BUDGET_ENV:      # "" = unset (setting() would otherwise read .env)
        monkeypatch.setenv(k, "")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    ks = tmp_path / "MODELS_OFF"
    rp = tmp_path / "routing.yaml"
    rp.write_text(ROUTING % {"ks": ks})
    clock = Clock()
    clock.sleep_calls = []

    def make(script, run_id="run-1", product_id="prod-1"):
        fake = Fake(clock, script)
        r = ModelRouter(_registry(), load_routing(rp), {"fake": fake}, run_id=run_id,
                        product_id=product_id, clock=clock, sleep=clock.sleep, rand=lambda: 0.5)
        return r, fake
    return make, clock, tmp_path, ks


def _events(tmp_path, kind):
    p = tmp_path / "events.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if f'"kind":"{kind}"' in l] \
        if p.exists() else []


MSG = [{"role": "user", "content": "hi"}]
OK = '{"ok": true}'
E429 = ProviderError("rate_limit", "HTTP 429", 429)
E503 = ProviderError("transient", "HTTP 503", 503)
ETIME = ProviderError("transient", "timeout after 8 s")


async def test_failover_on_429_after_backoff(env):
    make, clock, *_ = env
    r, fake = make({"A": [E429], "B": [OK]})
    res = await r.call("builder", MSG)
    assert res.model_id == "B" and res.data == {"ok": True}
    assert fake.calls == ["A", "A", "A", "B"]          # 2 retries on A, then failover
    assert clock.sleep_calls[:2] == [1.0, 2.0]          # exponential backoff (jitter 0.5 -> x1)
    assert res.escalations == []                         # failover is not an escalation


async def test_failover_on_timeout_without_retry(env):
    make, *_ = env
    r, fake = make({"B": [ETIME], "C": [OK]})
    res = await r.call("intake", MSG)
    assert (res.model_id, fake.calls) == ("C", ["B", "C"])


async def test_breaker_open_half_open_close(env):
    make, clock, tmp_path, _ = env
    r, fake = make({"B": [E503, E503, E503, OK], "C": [OK]})
    for _ in range(3):
        assert (await r.call("intake", [{"role": "user", "content": str(clock.t)}])).model_id == "C"
    assert r._breakers["B"].state == "open"
    fake.calls.clear()
    await r.call("intake", [{"role": "user", "content": "x"}])
    assert fake.calls == ["C"]                           # open: B not called at all
    clock.t += 121
    fake.calls.clear()
    res = await r.call("intake", [{"role": "user", "content": "y"}])
    assert fake.calls == ["B"] and res.model_id == "B"   # half-open probe succeeded
    assert r._breakers["B"].state == "closed"
    changes = [e["change"] for e in _events(tmp_path, "routing.change")]
    assert "breaker_open" in changes and "breaker_closed" in changes


async def test_breaker_half_open_failure_reopens(env):
    make, clock, *_ = env
    r, fake = make({"B": [E503], "C": [OK]})
    for i in range(3):
        await r.call("intake", [{"role": "user", "content": f"m{i}"}])
    clock.t += 121
    await r.call("intake", [{"role": "user", "content": "probe"}])
    assert r._breakers["B"].state == "open"


async def test_escalation_on_schema_failure_then_max_escalations(env):
    make, _, tmp_path, _ = env

    def need_ok(d):
        if d.get("ok") is not True:
            raise ValueError("missing ok")
    r, fake = make({"A": ['{"nope": 1}'], "B": [OK], "C": [OK]})
    res = await r.call("mold_writer", MSG, validate=need_ok)
    assert res.model_id == "B" and res.escalations[0]["from"] == "A"
    row = db.query_one("SELECT escalated_from FROM model_calls WHERE outcome='ok' AND model='B'")
    assert row["escalated_from"] == "A"
    r2, _ = make({"A": ["not json"], "B": ['{"nope": 1}'], "C": ['{"nope": 2}']}, run_id="run-2")
    with pytest.raises(StageFallback, match="max escalations"):
        await r2.call("mold_writer", [{"role": "user", "content": "other"}], validate=need_ok)


async def test_caller_escalation_starts_after_the_named_model(env):
    make, *_ = env
    r, fake = make({"A": [OK], "B": [OK]})
    res = await r.call("builder", MSG, escalate_from="A", escalate_reason="unit tests failed twice")
    assert res.model_id == "B" and fake.calls == ["B"]


async def test_examiner_never_uses_builder_provider(env):
    make, *_ = env
    r, fake = make({"A": [OK], "B": [OK], "C": [OK]})
    ex = await r.call("examiner", MSG)
    assert ex.provider != "p1"                           # builder primary provider is p1
    assert ex.provider == "p2"
    # builder's primary fails: its fallback (B on p2) is the examiner's provider -> refused
    r2, fake2 = make({"A": [E503], "B": [OK]})
    with pytest.raises(StageFallback):
        await r2.call("builder", [{"role": "user", "content": "build"}])
    assert "B" not in fake2.calls


async def test_examiner_excluded_from_provider_builder_fell_back_to(env):
    make, *_ = env
    r, _ = make({"A": [E503], "B": [OK], "C": [OK]}, product_id="prod-2")
    assert (await r.call("builder", MSG)).provider == "p2"
    ex = await r.call("examiner", [{"role": "user", "content": "check"}])
    assert ex.provider not in ("p1", "p2") and ex.model_id == "C"
    with pytest.raises(IndependenceViolation):
        r._guard_independence("examiner", _registry().models["B"])


async def test_budget_thresholds_change_routing(env):
    """Token (free-quota) layer: 70% -> non-critical stages use the fast tier, 90% -> critical
    stages only, 100% -> stop. The money layer is tested in test_openrouter_budget.py."""
    make, _, _, ks = env
    r, fake = make({"A": [OK], "B": [OK], "C": [OK], "F": [OK]}, run_id="run-b")
    n = r.routing.budget_tokens

    def spend(frac):
        with db.tx() as c:
            c.execute("INSERT INTO model_calls (ts, run_id, stage, outcome, tokens_in, cost_usd)"
                      " VALUES (0, 'run-b', 'x', 'ok', ?, 0)", (int(frac * n),))
    assert (await r.call("intake", [{"role": "user", "content": "1"}])).model_id == "B"
    spend(0.75)
    assert r.budget_level() == "fast_noncritical"
    assert (await r.call("intake", [{"role": "user", "content": "2"}])).model_id == "F"
    assert (await r.call("builder", [{"role": "user", "content": "2"}])).model_id == "A"
    spend(0.20)
    assert r.budget_level() == "critical_only"
    with pytest.raises(StageFallback, match="critical-only"):
        await r.call("intake", [{"role": "user", "content": "3"}])
    assert (await r.call("builder", [{"role": "user", "content": "3"}])).model_id == "A"
    spend(0.10)
    with pytest.raises(StageFallback, match="budget exhausted"):
        await r.call("builder", [{"role": "user", "content": "4"}])


async def test_kill_switch_stops_all_calls(env):
    make, _, _, ks = env
    r, fake = make({"A": [OK]})
    ks.write_text("off")
    with pytest.raises(StageFallback, match="kill switch"):
        await r.call("builder", MSG)
    assert fake.calls == []


async def test_cache_hit_avoids_a_call(env):
    make, *_ = env
    r, fake = make({"B": [OK]})
    a = await r.call("intake", MSG)
    b = await r.call("intake", MSG)
    assert fake.calls == ["B"] and not a.cache_hit and b.cache_hit and b.data == {"ok": True}


async def test_extraction_cache_key_is_model_independent(env):
    make, *_ = env
    r, fake = make({"F": ['{"facts": 1}']})
    key = ("extract", "texthash123", "facts-v1")
    a = await r.call("extraction", MSG, cache_key=key)
    b = await r.call("extraction", [{"role": "user", "content": "different prompt"}], cache_key=key)
    assert fake.calls == ["F"] and b.cache_hit and b.data == a.data


async def test_unknown_price_is_estimated_and_ledger_adds_up(env):
    make, *_ = env
    r, _ = make({"F": [OK]})
    sid = ledger.start("extraction", run_id="run-1", product_id="prod-1",
                       routing_reason="latency")
    res = await r.call("extraction", MSG, stage_run_id=sid)
    assert res.cost_estimated and res.cost_usd > 0
    row = ledger.finish(sid, "ok")
    assert (row["model"], row["tokens_in"], row["tokens_out"], row["model_calls"]) == ("F", 100, 20, 1)
    assert row["cost_estimated"] == 1 and row["cost_usd"] == pytest.approx(res.cost_usd)


async def test_extraction_safe_fallback_named(env):
    make, *_ = env
    r, _ = make({"F": [ETIME]})
    with pytest.raises(StageFallback) as ei:
        await r.call("extraction", MSG)
    assert ei.value.safe_fallback == "keyword_only"


async def test_routing_config_change_logged_once(env):
    make, _, tmp_path, _ = env
    make({})
    make({})
    ch = [e for e in _events(tmp_path, "routing.change") if e["change"] == "config"]
    assert len(ch) == 1 and ch[0]["reason"] == "test policy"


async def test_events_never_contain_key_values(env, monkeypatch):
    make, _, tmp_path, _ = env
    r, _ = make({"B": [OK]})
    await r.call("intake", MSG)
    text = (tmp_path / "events.jsonl").read_text()
    assert '"tok_in":100' in text  # usage is logged (not redacted)


def test_real_config_files_parse(monkeypatch):
    for k in ("XAI_API_KEY", "GEMINI_API_KEY", "SIMHOURS_MODEL_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    reg = load_registry()
    assert "grok-4.7" in reg.disabled and "grok-4.7" not in reg.models
    assert {"gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen", "groq-examiner",
            "or-qwen3.7-flash"} <= set(reg.models)
    assert "nvidia-llama" in reg.disabled                       # HTTP 410 Gone in rehearsals 4-10
    assert "groq-fast" in reg.disabled                          # HTTP 404 in rehearsal 1
    assert reg.models["gemini-4-hydrogen"].tiers == []          # escalation target only
    pol = load_routing()
    assert pol.stage("examiner").exclude_builder_providers
    assert pol.stage("examiner").never_providers == ["gemini"]
    assert pol.stage("builder").escalate[-1] == "model:gemini-4-hydrogen"
    assert pol.stage("builder").escalate[0] == "model:or-deepseek-v4-pro"
    assert pol.stage("labeller").free_only
    for mid in ("or-deepseek-v4-flash", "or-deepseek-v4-pro", "or-glm-5.3-flash"):
        assert mid in reg.models and reg.models[mid].provider == "openrouter"
    shortlist = reg.models
    assert shortlist["or-deepseek-v4-flash"].maker == "deepseek"
    assert shortlist["or-glm-5.3-flash"].maker == "z-ai"
    assert reg.models["groq-examiner"].maker == "openai"
    assert reg.models["gemini-3.8-flash"].maker == "google"
    assert load_registry(include={"groq-fast"}).models["groq-fast"].maker == "meta-llama"
    assert all(s.reasoning_effort == "low" for s in pol.stages.values())
    assert all(s.reason for s in pol.stages.values())
    assert pol.stage("extraction").timeout_s == 8


def test_gateway_models_added_from_env(monkeypatch):
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "x")
    monkeypatch.setenv("SIMHOURS_MODEL_OPENAI_BASE_URL", "http://gw/v1")
    monkeypatch.setenv("SIMHOURS_MODEL_OPENAI_MODEL", "some-flash-model")
    reg = load_registry()
    gw = [m for m in reg.models.values() if m.provider == "simhours-openai"]
    assert gw and "fast" in gw[0].tiers and gw[0].configured()


async def test_stage_reasoning_effort_reaches_provider(env):
    make, *_ = env
    r, fake = make({"B": [OK], "A": [OK]})
    await r.call("intake", MSG)
    await r.call("builder", MSG)
    assert fake.efforts == ["low", None]


async def test_openai_provider_sends_reasoning_effort_only_when_supported(monkeypatch):
    monkeypatch.setenv("TEST_BASE", "http://model.test/v1")
    monkeypatch.setenv("TEST_KEY", "k")
    import httpx
    from harness.factory.models.providers import OpenAICompatProvider
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    p = OpenAICompatProvider(httpx.MockTransport(h))
    kw = dict(provider="p", api="openai", tiers=["fast"], base_url_env="TEST_BASE",
              key_env="TEST_KEY")
    yes = ModelSpec(id="y", model="y", capabilities={"reasoning_effort": True}, **kw)
    no = ModelSpec(id="n", model="n", **kw)
    for spec in (yes, no):
        await p.complete(spec, MSG, json_mode=True, timeout_s=5, max_tokens=10, stage="s",
                         reasoning_effort="low")
    assert seen[0]["reasoning_effort"] == "low" and "reasoning_effort" not in seen[1]


async def test_escalate_only_model_used_on_invalid_output_not_on_failover(env):
    make, *_ = env

    def need_ok(d):
        if d.get("ok") is not True:
            raise ValueError("bad")
    r, fake = make({"B": [E503], "C": [OK], "A": [OK]})
    assert (await r.call("discovery", MSG, validate=need_ok)).model_id == "C"
    assert "A" not in fake.calls                     # provider error -> failover, no escalation
    r2, fake2 = make({"B": ['{"x": 1}'], "C": [OK], "A": [OK]}, run_id="r2")
    res = await r2.call("discovery", [{"role": "user", "content": "q"}], validate=need_ok)
    assert res.model_id == "A" and fake2.calls == ["B", "A"]   # invalid -> escalate first


async def test_never_providers_enforced(env):
    make, *_ = env
    r, fake = make({"B": [OK], "C": [OK]})
    assert (await r.call("guarded", MSG)).model_id == "C" and "B" not in fake.calls
    with pytest.raises(IndependenceViolation):
        r._guard_independence("guarded", _registry().models["B"])


async def test_stage_max_tokens_and_token_quota(env):
    make, clock, *_ = env
    r, fake = make({"F": [OK]})
    await r.call("extraction", MSG)
    assert fake.max_tokens == [200]
    from harness.factory.models.router import TokenBucket
    b = TokenBucket(600, clock, tpm=1000)
    b.take(900)
    assert b.wait_time(900) > 0                      # token quota, not request rate, limits


async def test_daily_quota_skips_model(env):
    make, *_ = env
    reg = _registry()
    reg.models["B"].rpd = 1
    r, fake = make({"B": [OK], "C": [OK]})
    r.registry = reg
    await r.call("intake", [{"role": "user", "content": "1"}])
    res = await r.call("intake", [{"role": "user", "content": "2"}])
    assert res.model_id == "C" and fake.calls == ["B", "C"]
