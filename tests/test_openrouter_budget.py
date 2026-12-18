"""OpenRouter money layers with fake providers / mock HTTP only: actual vs estimated cost, the
pre-call gate, run thresholds 70/90/100, the weekly reserve, maker separation through one
gateway, the 6 h price cache, request headers + usage accounting, reconcile with the gateway."""
import json
import time

import httpx
import pytest

from harness import config
from harness.factory import db
from harness.factory.models import openrouter
from harness.factory.models.providers import OpenAICompatProvider, ProviderError, Reply
from harness.factory.models.registry import ModelSpec, Registry, load_registry, load_routing
from harness.factory.models.router import IndependenceViolation, ModelRouter, StageFallback

ROUTING = """
version: 1
critical_stages: [builder, mold_writer, examiner, gate]
budget:
  run_usd: 1.0
  weekly_usd: 3.0
  weekly_reserve_usd: 0.5
  free_only_from: 0.70
  paid_core_only_from: 0.90
  paid_critical_stages: [builder, mold_writer, examiner]
  paid_core_stages: [builder, mold_writer]
  kill_switch_file: %(ks)s
stages:
  builder: {chain: [model:P, model:G], timeout_s: 120, max_tokens: 1000, reason: code}
  mold_writer: {chain: [model:P, model:G], timeout_s: 120, max_tokens: 1000, reason: mold}
  intake: {chain: [model:P, model:G], timeout_s: 60, max_tokens: 1000, reason: speed}
  discovery: {chain: [model:P, model:G], timeout_s: 60, max_tokens: 1000, max_cost_per_call: 0.001, reason: cap}
  labeller: {chain: [model:P, model:G], free_only: true, timeout_s: 30, max_tokens: 100, reason: free}
  examiner: {chain: [model:X, model:Q, model:N], exclude_builder_providers: true, timeout_s: 120, max_tokens: 1000, reason: indep}
changelog:
  - {at: "2026-12-18", change: test, reason: test policy}
"""
BUDGET_ENV = ("RUN_BUDGET_USD", "SIMHOURS_BUDGET_USD", "FACTORY_BUDGET_TOKENS",
              "OPENROUTER_WEEKLY_BUDGET_USD", "FACTORY_REHEARSAL")
MSG = [{"role": "user", "content": "hi"}]
OK = '{"ok": true}'


def _registry(**over):
    def m(mid, provider, model, price):
        return ModelSpec(id=mid, provider=provider, api="fake", model=model, tiers=["high"],
                         price_in=price, price_out=price, rpm=600)
    ms = {
        "P": m("P", "openrouter", "deepseek/deepseek-v4-flash", 10.0),    # paid: 1000 tok = 0.01
        "P2": m("P2", "openrouter", "openai/gpt-5-mini", 10.0),
        "Q": m("Q", "openrouter", "qwen/qwen3-coder", 10.0),
        "U": m("U", "openrouter", "mystery/unpriced", None),             # unknown price = paid
        "G": m("G", "gemini", "gemini-3.8-flash", 0.0),                  # free, maker google
        "X": m("X", "groq", "openai/gpt-oss-120b", 0.0),                 # free, maker openai
        "N": m("N", "nvidia", "meta/llama-3.3-70b-instruct", 0.0),       # free, maker meta-llama
    }
    ms.update(over)
    return Registry(ms)


class Fake:
    def __init__(self, script):
        self.script, self.calls = script, []

    async def complete(self, spec, messages, *, json_mode, timeout_s, max_tokens, stage,
                       reasoning_effort=None):
        self.calls.append(spec.id)
        out = self.script.get(spec.id, OK)
        if isinstance(out, Exception):
            raise out
        if isinstance(out, Reply):
            return out
        return Reply(out, 100, 20, spec.model)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in BUDGET_ENV:
        monkeypatch.setenv(k, "")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "h.db")
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")
    rp = tmp_path / "routing.yaml"
    rp.write_text(ROUTING % {"ks": tmp_path / "MODELS_OFF"})

    def make(script=None, run_id="run-1", reg=None, routing=None):
        fake = Fake(script or {})
        r = ModelRouter(reg or _registry(), routing or load_routing(rp), {"fake": fake},
                        run_id=run_id, product_id="prod-1")
        return r, fake
    return make, tmp_path


def spend(usd, run_id="run-1"):
    with db.tx() as c:
        c.execute("INSERT INTO model_calls (ts, run_id, stage, outcome, cost_usd) VALUES"
                  " (?, ?, 'x', 'ok', ?)", (time.time(), run_id, usd))


def _events(tmp_path, kind):
    p = tmp_path / "events.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if f'"kind":"{kind}"' in l] \
        if p.exists() else []


# ---------------------------------------------------------------- cost: actual vs estimated
async def test_actual_cost_from_usage_wins_over_token_estimate(env):
    make, _ = env
    r, _ = make({"P": Reply(OK, 1000, 500, "deepseek/deepseek-v4-flash", cost_usd=0.00123)})
    res = await r.call("builder", MSG)
    assert res.cost_usd == pytest.approx(0.00123) and res.cost_estimated is False
    row = db.query_one("SELECT cost_usd, cost_estimated, gateway, maker, budget_state FROM"
                       " model_calls WHERE model='P'")
    assert row["cost_usd"] == pytest.approx(0.00123) and row["cost_estimated"] == 0
    assert row["gateway"] == "openrouter" and row["maker"] == "deepseek"
    assert json.loads(row["budget_state"])["paid_level"] == "normal"


async def test_no_usage_cost_falls_back_to_tokens_times_price(env):
    make, tmp = env
    r, _ = make({"P": Reply(OK, 1000, 500, "x")})
    res = await r.call("builder", MSG)
    assert res.cost_usd == pytest.approx(1500 * 10.0 / 1e6) and res.cost_estimated is False
    reg = _registry()
    _, est = reg.cost(reg.models["U"], 1000, 500)
    assert est is True                                       # unknown price -> "estimated"
    ev = _events(tmp, "model.call")[-1]
    assert ev["gateway"] == "openrouter" and ev["maker"] == "deepseek" and ev["budget"]


# ---------------------------------------------------------------- pre-call gate
async def test_pre_call_gate_blocks_over_cap_call_and_reroutes_to_free(env):
    make, tmp = env
    r, fake = make()
    spend(0.995)                                     # run cap 1.0; builder is a core stage
    res = await r.call("builder", MSG, max_tokens=1000)     # est 0.01 -> 1.005 > 1.0
    assert res.model_id == "G" and fake.calls == ["G"]
    assert any(a["model"] == "P" and "run budget" in a.get("reason", "") for a in res.attempts)
    res2 = await r.call("builder", [{"role": "user", "content": "small"}], max_tokens=400)
    assert res2.model_id == "P"                      # est 0.004 -> 0.999 <= 1.0: allowed
    ch = _events(tmp, "routing.change")
    assert any(e.get("change") == "budget_reroute" and e.get("stage") == "builder" for e in ch)


async def test_per_call_cost_cap_and_free_only_stage(env):
    make, _ = env
    r, fake = make()
    assert (await r.call("discovery", MSG)).model_id == "G"     # est 0.01 > cap 0.001
    assert (await r.call("labeller", MSG)).model_id == "G"      # free-only stage
    assert "P" not in fake.calls


async def test_unknown_price_counts_as_paid(env):
    make, _ = env
    reg = _registry()
    assert reg.models["U"].paid and reg.models["P"].paid and not reg.models["G"].paid
    r, _ = make()
    assert r._paid_block("labeller", reg.models["U"], 10, 100) == "stage is free-only"


# ---------------------------------------------------------------- run thresholds
async def test_run_thresholds_70_90_100(env):
    make, _ = env
    r, fake = make()
    reg = _registry()
    assert (await r.call("intake", [{"role": "user", "content": "a"}])).model_id == "P"
    spend(0.70)
    assert r.paid_level() == "critical_only"
    assert (await r.call("intake", [{"role": "user", "content": "b"}])).model_id == "G"
    assert (await r.call("builder", [{"role": "user", "content": "b"}])).model_id == "P"
    assert r._paid_block("examiner", reg.models["Q"], 0, 100) is None     # critical: may pay
    spend(0.21)                                      # 0.91 (+ the small calls above)
    assert r.paid_level() == "core_only"
    assert r._paid_block("examiner", reg.models["Q"], 0, 100) is not None
    assert (await r.call("mold_writer", [{"role": "user", "content": "c"}],
                         max_tokens=100)).model_id == "P"
    spend(0.10)
    assert r.paid_level() == "no_paid"
    assert (await r.call("builder", [{"role": "user", "content": "d"}])).model_id == "G"


async def test_budget_never_fails_a_run_only_falls_back(env):
    make, _ = env
    r, _ = make({"G": ProviderError("transient", "HTTP 503", 503)})
    spend(1.0)
    with pytest.raises(StageFallback):               # the orchestrator's safe path, not a crash
        await r.call("builder", MSG)


# ---------------------------------------------------------------- weekly reserve
async def test_weekly_reserve_is_never_spent(env):
    make, _ = env
    r, fake = make()
    assert r.weekly_spendable() == pytest.approx(2.5)
    spend(2.495, run_id="other-run")                 # other runs this week count
    res = await r.call("builder", MSG, max_tokens=1000)      # +0.01 would touch the reserve
    assert res.model_id == "G"
    assert any("weekly reserve" in a.get("reason", "") for a in res.attempts)
    spend(0.01, run_id="other-run")
    assert r.paid_level() == "no_paid"


async def test_weekly_layer_uses_gateway_figure_when_larger(env):
    make, _ = env
    r, _ = make()
    db.kv_set("paid_week", json.dumps({"week_start": r.week_start_ts(), "usd": 2.6}))
    assert r.spent_week_usd() == pytest.approx(2.6) and r.paid_level() == "no_paid"
    db.kv_set("paid_week", json.dumps({"week_start": r.week_start_ts() - 7 * 86400, "usd": 9}))
    assert r.spent_week_usd() == 0.0                 # last week's figure is ignored


def test_week_starts_monday_utc():
    import datetime as dt
    fri = dt.datetime(2026, 12, 18, 15, 0, tzinfo=dt.timezone.utc).timestamp()
    start = dt.datetime.fromtimestamp(ModelRouter.week_start_ts(fri), dt.timezone.utc)
    assert (start.year, start.month, start.day, start.hour) == (2026, 12, 14, 0)
    assert start.weekday() == 0


# ---------------------------------------------------------------- maker separation
async def test_examiner_maker_differs_from_builder_maker_through_openrouter(env):
    make, tmp = env
    rp = tmp / "routing2.yaml"
    rp.write_text((tmp / "routing.yaml").read_text().replace(
        "builder: {chain: [model:P, model:G]", "builder: {chain: [model:P2, model:G]"))
    r, fake = make(routing=load_routing(rp))
    assert r.builder_primary_maker() == "openai"
    ex = await r.call("examiner", MSG)
    assert ex.model_id == "Q" and "X" not in fake.calls   # X is openai via Groq: same maker
    with pytest.raises(IndependenceViolation):
        r._guard_independence("examiner", _registry().models["X"])


async def test_maker_separation_holds_under_builder_fallback(env):
    make, tmp = env
    rp = tmp / "routing3.yaml"
    rp.write_text((tmp / "routing.yaml").read_text().replace(
        "builder: {chain: [model:P, model:G]", "builder: {chain: [model:P, model:P2]"))
    r, fake = make({"P": ProviderError("transient", "HTTP 503", 503)}, routing=load_routing(rp))
    b = await r.call("builder", MSG)
    assert b.model_id == "P2"                        # fell back to an openai model
    ex = await r.call("examiner", [{"role": "user", "content": "check"}])
    assert ex.model_id == "Q"                        # openai (X) excluded; same gateway is fine
    assert r._reserved("builder") >= {"openai"} and "qwen" in r._reserved("examiner")


def test_makers_derived_from_model_ids_not_gateways():
    reg = _registry()
    assert {k: v.maker for k, v in reg.models.items()} == {
        "P": "deepseek", "P2": "openai", "Q": "qwen", "U": "mystery", "G": "google",
        "X": "openai", "N": "meta-llama"}


# ---------------------------------------------------------------- price cache
MODELS_DOC = {"data": [
    {"id": "deepseek/deepseek-v4-flash", "context_length": 1048576,
     "pricing": {"prompt": "0.00000009", "completion": "0.00000018"},
     "supported_parameters": ["tools", "response_format", "temperature"]},
    {"id": "other/model", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]}


async def test_price_cache_refresh_every_6h(env, monkeypatch):
    _, tmp = env
    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://or.test/api/v1")
    path = tmp / "models.yaml"
    path.write_text("models:\n  or-ds:\n    provider: openrouter\n    api: openai\n"
                    "    model: deepseek/deepseek-v4-flash\n    tiers: []\n"
                    "    price_per_mtok: {input: null, output: null}\n")
    hits = []

    def h(req):
        hits.append(str(req.url))
        return httpx.Response(200, json=MODELS_DOC)
    t = httpx.MockTransport(h)
    assert await openrouter.refresh_prices(path, now=1000.0, transport=t) is True
    assert hits == ["http://or.test/api/v1/models"]
    assert await openrouter.refresh_prices(path, now=1000.0 + 3600, transport=t) is False
    assert len(hits) == 1                                    # still fresh: no fetch
    assert await openrouter.refresh_prices(path, now=1000.0 + 6 * 3600 + 1, transport=t) is True
    assert len(hits) == 2
    st = openrouter.stored(path)
    assert set(st["models"]) == {"deepseek/deepseek-v4-flash"}  # only models we route to
    m = load_registry(path, include_gateway=False).models["or-ds"]
    assert (m.price_in, m.price_out) == (pytest.approx(0.09), pytest.approx(0.18))
    assert m.maker == "deepseek" and m.paid
    # a rewrite keeps the hand-written part and replaces only the generated section
    assert await openrouter.refresh_prices(path, force=True, now=99999.0, transport=t)
    assert path.read_text().count(openrouter.MARKER) == 1 and "or-ds:" in path.read_text()


async def test_price_fetch_failure_keeps_old_prices(env, monkeypatch):
    _, tmp = env
    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://or.test/api/v1")
    path = tmp / "models.yaml"
    path.write_text("models: {}\n")
    t = httpx.MockTransport(lambda req: httpx.Response(503))
    assert await openrouter.refresh_prices(path, force=True, transport=t) is False
    assert _events(tmp, "openrouter.prices_failed")


# ---------------------------------------------------------------- provider request/response
async def test_openrouter_request_has_usage_accounting_and_app_headers(monkeypatch):
    monkeypatch.setenv("OR_BASE", "http://or.test/api/v1")
    monkeypatch.setenv("OR_KEY", "k")
    seen = []

    def h(req):
        seen.append((dict(req.headers), json.loads(req.content)))
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0005}})
    p = OpenAICompatProvider(httpx.MockTransport(h))
    kw = dict(api="openai", tiers=[], base_url_env="OR_BASE", key_env="OR_KEY")
    orm = ModelSpec(id="o", provider="openrouter", model="deepseek/deepseek-v4-flash", **kw)
    other = ModelSpec(id="g", provider="gemini", model="gemini-3.8-flash", **kw)
    r1 = await p.complete(orm, MSG, json_mode=True, timeout_s=5, max_tokens=10, stage="s")
    await p.complete(other, MSG, json_mode=True, timeout_s=5, max_tokens=10, stage="s")
    h1, b1 = seen[0]
    assert b1["usage"] == {"include": True} and h1.get("x-title") == "delivery-harness"
    assert r1.cost_usd == pytest.approx(0.0005)
    h2, b2 = seen[1]
    assert "usage" not in b2 and "x-title" not in h2


# ---------------------------------------------------------------- reconcile
async def test_reconcile_stores_gateway_weekly_usage_and_logs_spend_vs_limit(env, monkeypatch):
    make, tmp = env
    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://or.test/api/v1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    seen = []

    def h(req):
        seen.append(req.headers.get("authorization"))
        return httpx.Response(200, json={"data": {"usage_weekly": 1.25, "limit": 3.0,
                                                  "limit_remaining": 1.75}})
    r, _ = make()
    spend(0.40)
    st = await openrouter.reconcile(r, transport=httpx.MockTransport(h))
    assert seen == ["Bearer sk-test"]
    assert st["remote_week_usd"] == 1.25 and st["week_usd"] == pytest.approx(1.25)
    ev = _events(tmp, "budget.reconcile")[-1]
    assert ev["remote_limit"] == 3.0 and ev["week_cap"] == pytest.approx(2.5)
    assert "sk-test" not in (tmp / "events.jsonl").read_text()


async def test_reconcile_failure_never_raises(env, monkeypatch):
    make, tmp = env
    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://or.test/api/v1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    r, _ = make()
    st = await openrouter.reconcile(r, transport=httpx.MockTransport(lambda q: httpx.Response(500)))
    assert st["remote_week_usd"] is None and _events(tmp, "openrouter.reconcile_failed")


async def test_openrouter_caps_reasoning_and_empty_truncated_answer_fails_over(monkeypatch):
    monkeypatch.setenv("OR_BASE", "http://or.test/api/v1")
    monkeypatch.setenv("OR_KEY", "k")
    seen = []

    def h(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 50}})
    p = OpenAICompatProvider(httpx.MockTransport(h))
    orm = ModelSpec(id="o", provider="openrouter", model="deepseek/deepseek-v4-flash", api="openai",
                    tiers=[], base_url_env="OR_BASE", key_env="OR_KEY")
    with pytest.raises(ProviderError) as e:
        await p.complete(orm, MSG, json_mode=True, timeout_s=5, max_tokens=50, stage="s", reasoning_effort="low")
    assert e.value.kind == "truncated"
    assert seen[0]["reasoning"] == {"enabled": False}                   # thinking off at "low"
    seen.clear()
    with pytest.raises(ProviderError):
        await p.complete(orm, MSG, json_mode=True, timeout_s=5, max_tokens=50, stage="s", reasoning_effort="high")
    assert seen[0]["reasoning"] == {"effort": "high", "exclude": True}


def test_parse_json_tolerates_prose_and_trailing_commas():
    from harness.factory.models.router import _parse_json
    assert _parse_json('Sure: {"a": [1, 2,], "b": {"c": 1,},} done') == {"a": [1, 2], "b": {"c": 1}}
    assert _parse_json('```json\n{"x": 1}\n```') == {"x": 1}
    with pytest.raises(ValueError):
        _parse_json("no json here")
