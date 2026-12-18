"""Model router: per-stage chains from routing.yaml, failover, escalation, breakers, token buckets,
budget levels, response cache, examiner independence, and evidence for every call.

    router = ModelRouter(load_registry(), load_routing(), default_providers(), run_id=..., ...)
    res = await router.call("mold_writer", messages, validate=check_fn, stage_run_id=ledger_id)

Failover (provider error: 429 after retries, 5xx, timeout, other 4xx) moves to the next model and
is not an escalation. Escalation (output failed validation, or the caller asks via escalate_from,
e.g. after unit tests failed twice) also moves to the next model; at most max_escalations per call.
When nothing is left, StageFallback is raised and the caller applies the stage's safe fallback.

Independence (hard rule): the examiner never uses a provider the builder uses or has tried for the
same product (or run), and the builder never falls back to a provider the examiner has used.
Providers are reserved before the request is sent, so parallel stages cannot cross.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from harness import events
from harness.factory import db
from harness.factory.models.providers import ProviderError
from harness.factory.models.registry import ModelSpec, Registry, RoutingPolicy

BUILDER, EXAMINER = "builder", "examiner"


class StageFallback(Exception):
    """No model produced a usable answer; the caller must apply the stage's safe fallback."""

    def __init__(self, stage: str, reason: str, attempts: list[dict] | None = None,
                 safe_fallback: str | None = None):
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason
        self.attempts = attempts or []
        self.safe_fallback = safe_fallback


class IndependenceViolation(RuntimeError):
    pass


@dataclass
class CallResult:
    text: str
    data: Any
    model_id: str
    provider: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    cost_estimated: bool
    latency_s: float
    cache_hit: bool
    escalations: list[dict] = field(default_factory=list)
    attempts: list[dict] = field(default_factory=list)


class TokenBucket:
    """Requests-per-minute bucket, plus an optional tokens-per-minute bucket (free-tier quotas)."""

    def __init__(self, rpm: int, clock: Callable[[], float], tpm: int | None = None):
        self.rate = max(rpm, 1) / 60.0
        self.capacity = max(1.0, rpm / 4)
        self.tokens = self.capacity
        self.tpm = tpm
        self.t_rate = (tpm or 0) / 60.0
        self.t_cap = float(tpm or 0)
        self.t_avail = self.t_cap
        self.clock = clock
        self.t = clock()

    def _refill(self) -> None:
        now = self.clock()
        dt = now - self.t
        self.tokens = min(self.capacity, self.tokens + dt * self.rate)
        if self.tpm:
            self.t_avail = min(self.t_cap, self.t_avail + dt * self.t_rate)
        self.t = now

    def wait_time(self, est_tokens: int = 0) -> float:
        self._refill()
        w = 0.0 if self.tokens >= 1 else (1 - self.tokens) / self.rate
        if self.tpm:
            need = min(est_tokens, self.t_cap)
            if self.t_avail < need:
                w = max(w, (need - self.t_avail) / self.t_rate)
        return w

    def take(self, est_tokens: int = 0) -> None:
        self._refill()
        self.tokens -= 1
        if self.tpm:
            self.t_avail -= min(est_tokens, self.t_cap)


class Breaker:
    """closed -> (errors in window) -> open -> (open_s elapsed) -> half_open: one probe ->
    success: closed | failure: open again."""

    def __init__(self, errors: int, window_s: float, open_s: float, clock: Callable[[], float]):
        self.n, self.window, self.open_s, self.clock = errors, window_s, open_s, clock
        self.errs: deque[float] = deque()
        self.state = "closed"
        self.opened_at = 0.0
        self.probing = False

    def allow(self) -> bool:
        if self.state == "open" and self.clock() - self.opened_at >= self.open_s:
            self.state, self.probing = "half_open", False
        if self.state == "closed":
            return True
        if self.state == "half_open" and not self.probing:
            self.probing = True
            return True
        return False

    def error(self) -> str | None:
        """Record an error; returns the new state if it changed."""
        now = self.clock()
        if self.state == "half_open":
            self.state, self.opened_at, self.probing = "open", now, False
            return "open"
        self.errs.append(now)
        while self.errs and now - self.errs[0] > self.window:
            self.errs.popleft()
        if self.state == "closed" and len(self.errs) >= self.n:
            self.state, self.opened_at = "open", now
            self.errs.clear()
            return "open"
        return None

    def success(self) -> str | None:
        if self.state == "half_open":
            self.state, self.probing = "closed", False
            self.errs.clear()
            return "closed"
        return None


def _parse_json(text: str) -> Any:
    t = text.strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", t, re.S)
    if m:
        t = m.group(1)
    return json.loads(t)


class ModelRouter:
    def __init__(self, registry: Registry, routing: RoutingPolicy, providers: dict[str, Any], *,
                 run_id: str = "", product_id: str = "",
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep,
                 rand: Callable[[], float] = random.random):
        self.registry, self.routing, self.providers = registry, routing, providers
        self.run_id, self.product_id = run_id, product_id
        self.clock, self.sleep, self.rand = clock, sleep, rand
        self._buckets: dict[str, TokenBucket] = {}
        self._breakers: dict[str, Breaker] = {}
        self._escalations_by_stage: dict[str, int] = {}
        self._check_config_change()

    # ---------------------------------------------------------------- state & evidence
    def _check_config_change(self) -> None:
        old = db.kv_get("routing_hash")
        if old != self.routing.content_hash:
            events.log("routing.change", change="config", old_hash=old,
                       new_hash=self.routing.content_hash, reason=self.routing.last_change_reason)
            db.kv_set("routing_hash", self.routing.content_hash)

    def _scope(self) -> str:
        return self.product_id or self.run_id or "global"

    def _reserved(self, role: str) -> set[str]:
        v = db.kv_get(f"providers:{role}:{self._scope()}")
        return set(json.loads(v)) if v else set()

    def _reserve(self, role: str, provider: str) -> None:
        s = self._reserved(role)
        if provider not in s:
            s.add(provider)
            db.kv_set(f"providers:{role}:{self._scope()}", json.dumps(sorted(s)))

    def builder_primary_provider(self) -> str | None:
        try:
            chain = self._expand(self.routing.stage(BUILDER).chain)
        except KeyError:
            return None
        return chain[0].provider if chain else None

    def spent_usd(self) -> float:
        if not self.run_id:
            return 0.0
        row = db.query_one("SELECT COALESCE(SUM(cost_usd),0) AS s FROM model_calls WHERE run_id=?",
                           (self.run_id,))
        return float(row["s"]) if row else 0.0

    def spent_tokens(self) -> int:
        if not self.run_id:
            return 0
        row = db.query_one("SELECT COALESCE(SUM(tokens_in),0)+COALESCE(SUM(tokens_out),0) AS s"
                           " FROM model_calls WHERE run_id=?", (self.run_id,))
        return int(row["s"]) if row else 0

    def budget_level(self) -> str:
        """Spend fraction = the larger of cost/budget_usd and tokens/budget_tokens."""
        if self.routing.kill_switch_file.exists():
            return "stopped"
        fracs = []
        if self.routing.budget_usd > 0:
            fracs.append(self.spent_usd() / self.routing.budget_usd)
        if self.routing.budget_tokens > 0:
            fracs.append(self.spent_tokens() / self.routing.budget_tokens)
        if not fracs:
            return "stopped"
        frac = max(fracs)
        if frac >= 1.0:
            return "stopped"
        if frac >= self.routing.critical_only_from:
            return "critical_only"
        if frac >= self.routing.fast_tier_from:
            return "fast_noncritical"
        return "normal"

    def _calls_today(self, m: ModelSpec) -> int:
        row = db.query_one("SELECT COUNT(*) AS n FROM model_calls WHERE model=? AND ts>=? AND"
                           " cache_hit=0 AND outcome NOT IN ('skipped')",
                           (m.id, time.time() - 86400))
        return int(row["n"]) if row else 0

    def _log_call(self, *, stage: str, m: ModelSpec | None, outcome: str, latency: float = 0.0,
                  tin: int = 0, tout: int = 0, cost: float = 0.0, est: bool = False,
                  cache_hit: bool = False, escalated_from: str | None = None, reason: str = "",
                  stage_run_id: str | None = None) -> None:
        provider, model = (m.provider, m.id) if m else ("", "")
        with db.tx() as c:
            c.execute("INSERT INTO model_calls (ts, run_id, product_id, stage, stage_run_id, provider,"
                      " model, outcome, latency_s, tokens_in, tokens_out, cost_usd, cost_estimated,"
                      " cache_hit, escalated_from, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (time.time(), self.run_id, self.product_id, stage, stage_run_id, provider,
                       model, outcome, round(latency, 3), tin, tout, cost, int(est), int(cache_hit),
                       escalated_from, reason[:300]))
        # event field names avoid "token" (the event log redacts any key containing it)
        events.log("model.call", stage=stage, provider=provider, model=model, outcome=outcome,
                   latency_s=round(latency, 3), tok_in=tin, tok_out=tout, cost_usd=cost,
                   cost_estimated=est, cache_hit=cache_hit, escalated_from=escalated_from,
                   reason=reason[:300], run_id=self.run_id, product_id=self.product_id,
                   stage_run_id=stage_run_id)

    def stats(self, window_s: float = 900.0) -> list[dict]:
        """Rolling latency, success rate and error rate per (stage, model) over window_s."""
        rows = db.query(
            "SELECT stage, model, COUNT(*) AS n, SUM(outcome='ok') AS ok,"
            " SUM(outcome IN ('rate_limited','transient','fatal')) AS err,"
            " AVG(CASE WHEN outcome='ok' THEN latency_s END) AS lat, SUM(cost_usd) AS cost"
            " FROM model_calls WHERE ts >= ? AND cache_hit=0 GROUP BY stage, model",
            (time.time() - window_s,))
        return [{"stage": r["stage"], "model": r["model"], "calls": r["n"],
                 "success_rate": round((r["ok"] or 0) / r["n"], 3),
                 "error_rate": round((r["err"] or 0) / r["n"], 3),
                 "avg_latency_s": round(r["lat"], 3) if r["lat"] is not None else None,
                 "cost_usd": round(r["cost"] or 0, 6)} for r in rows]

    # ---------------------------------------------------------------- chain
    def _expand(self, selectors: list[str]) -> list[ModelSpec]:
        out: list[ModelSpec] = []
        for sel in selectors:
            kind, _, val = sel.partition(":")
            val, _, prov = val.partition("@")
            if kind == "model":
                cands = [self.registry.models[val]] if val in self.registry.models else []
            elif kind == "tier":
                cands = self.registry.in_tier(val, prov or None)
            elif kind == "provider":
                cands = sorted((m for m in self.registry.models.values() if m.provider == val),
                               key=lambda m: ("high mid fast".find(m.tiers[0]) if m.tiers else 9,
                                              m.id))
            else:
                raise ValueError(f"bad selector {sel!r}")
            for m in cands:
                if m.configured() and m not in out:
                    out.append(m)
        return out

    def _filter(self, stage: str, models: list[ModelSpec]) -> list[ModelSpec]:
        pol = self.routing.stage(stage)
        banned = set(pol.never_providers)
        if stage == EXAMINER or pol.exclude_builder_providers:
            banned |= self._reserved(BUILDER)
            bp = self.builder_primary_provider()
            if bp:
                banned.add(bp)
        elif stage == BUILDER:
            banned |= self._reserved(EXAMINER)
        return [m for m in models if m.provider not in banned]

    def chain(self, stage: str) -> list[ModelSpec]:
        """Failover chain after budget level and exclusions; raises StageFallback if empty."""
        pol = self.routing.stage(stage)
        level = self.budget_level()
        critical = stage in self.routing.critical_stages
        if level == "stopped":
            reason = ("kill switch" if self.routing.kill_switch_file.exists()
                      else "budget exhausted")
            raise StageFallback(stage, reason, safe_fallback=pol.safe_fallback)
        if level == "critical_only" and not critical:
            raise StageFallback(stage, "budget past critical-only threshold",
                                safe_fallback=pol.safe_fallback)
        selectors = pol.chain
        if level == "fast_noncritical" and not critical:
            selectors = ["tier:fast"]
        models = self._filter(stage, self._expand(selectors))
        if not models:
            raise StageFallback(stage, "no eligible model", safe_fallback=pol.safe_fallback)
        return models

    def escalation_chain(self, stage: str) -> list[ModelSpec]:
        """Models tried first on invalid output (not on provider errors)."""
        pol = self.routing.stage(stage)
        if self.budget_level() != "normal" and stage not in self.routing.critical_stages:
            return []
        return self._filter(stage, self._expand(pol.escalate))

    def _cache_key(self, stage: str, m: ModelSpec | None, messages: list, json_mode: bool,
                   cache_key: tuple | None) -> str:
        basis = ["custom", list(cache_key)] if cache_key is not None else \
            [stage, m.id if m else "", messages, json_mode]
        return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()

    def _cache_get(self, key: str) -> dict | None:
        row = db.query_one("SELECT response_json FROM model_cache WHERE key=?", (key,))
        return json.loads(row["response_json"]) if row else None

    def _cache_put(self, key: str, stage: str, model: str, payload: dict) -> None:
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO model_cache VALUES (?,?,?,?,?)",
                      (key, stage, model, json.dumps(payload), time.time()))

    def _breaker(self, m: ModelSpec) -> Breaker:
        if m.id not in self._breakers:
            r = self.routing
            self._breakers[m.id] = Breaker(r.breaker_errors, r.breaker_window_s, r.breaker_open_s,
                                           self.clock)
        return self._breakers[m.id]

    def _bucket(self, m: ModelSpec) -> TokenBucket:
        """Free-tier quotas are per model (one bucket per registry model)."""
        if m.id not in self._buckets:
            self._buckets[m.id] = TokenBucket(m.rpm, self.clock, m.tpm)
        return self._buckets[m.id]

    def _breaker_event(self, m: ModelSpec, change: str | None, stage: str) -> None:
        if change == "open":
            events.log("routing.change", change="breaker_open", model=m.id, provider=m.provider,
                       stage=stage, reason=f"{self.routing.breaker_errors} errors within "
                       f"{self.routing.breaker_window_s:.0f} s; traffic goes to the fallback for "
                       f"{self.routing.breaker_open_s:.0f} s")
        elif change == "closed":
            events.log("routing.change", change="breaker_closed", model=m.id, provider=m.provider,
                       stage=stage, reason="half-open probe succeeded")

    def _note_escalation(self, stage: str) -> None:
        n = self._escalations_by_stage.get(stage, 0) + 1
        self._escalations_by_stage[stage] = n
        if n == 3:
            events.log("routing.change", change="escalation_pattern", stage=stage,
                       reason=f"{n} escalations in this run: the stage's primary model is not "
                       "good enough for it; consider starting it one tier higher")

    # ---------------------------------------------------------------- call
    async def call(self, stage: str, messages: list[dict[str, str]], *, json_mode: bool = True,
                   validate: Callable[[Any], None] | None = None, cache_key: tuple | None = None,
                   stage_run_id: str | None = None, max_tokens: int | None = None,
                   escalate_from: str | None = None, escalate_reason: str = "") -> CallResult:
        """Failover walks `chain`; an invalid output (or escalate_from) takes the next model from
        `escalate` first, then the rest of the chain. At most max_escalations per call."""
        pol = self.routing.stage(stage)
        max_tokens = max_tokens or pol.max_tokens
        chain = self.chain(stage)
        esc_queue = [m for m in self.escalation_chain(stage) if m not in chain]
        escalations: list[dict] = []
        attempts: list[dict] = []
        tried: set[str] = set()
        want_escalation = False
        if escalate_from:
            tried.add(escalate_from)
            escalations.append({"from": escalate_from, "reason": escalate_reason or "caller"})
            self._note_escalation(stage)
            want_escalation = True
            ids = [m.id for m in chain]
            if escalate_from in ids:  # chain models up to and including it count as tried
                tried.update(ids[:ids.index(escalate_from) + 1])
        deadline = self.clock() + pol.timeout_s
        est_tokens = sum(len(m_["content"]) for m_ in messages) // 4 + max_tokens

        if cache_key is not None:  # model-independent key (e.g. extraction by text hash)
            hit = self._cache_get(self._cache_key(stage, None, messages, json_mode, cache_key))
            if hit:
                return self._from_cache(stage, hit, stage_run_id)

        def next_model() -> ModelSpec | None:
            if want_escalation:
                for m_ in esc_queue:
                    if m_.id not in tried:
                        return m_
            for m_ in chain:
                if m_.id not in tried:
                    return m_
            return None

        prev_model: str | None = escalate_from
        while (m := next_model()) is not None:
            tried.add(m.id)
            if cache_key is None:
                hit = self._cache_get(self._cache_key(stage, m, messages, json_mode, None))
                if hit:
                    return self._from_cache(stage, hit, stage_run_id)
            remaining = deadline - self.clock()
            if remaining <= 0:
                attempts.append({"model": m.id, "outcome": "skipped", "reason": "stage timeout"})
                break
            br = self._breaker(m)
            if not br.allow():
                attempts.append({"model": m.id, "outcome": "skipped", "reason": "breaker open"})
                continue
            if m.rpd and self._calls_today(m) >= m.rpd:
                attempts.append({"model": m.id, "outcome": "skipped", "reason": "daily quota"})
                continue
            bucket = self._bucket(m)
            wait = bucket.wait_time(est_tokens)
            if wait > remaining:
                attempts.append({"model": m.id, "outcome": "skipped", "reason": "rate bucket"})
                continue
            if wait:
                await self.sleep(wait)
            self._guard_independence(stage, m)
            provider = self.providers[m.api]
            for rl_try in range(self.routing.rl_retries + 1):
                remaining = deadline - self.clock()
                if remaining <= 0:
                    break
                bucket.take(est_tokens)
                t0 = self.clock()
                try:
                    reply = await provider.complete(m, messages, json_mode=json_mode,
                                                    timeout_s=remaining, max_tokens=max_tokens,
                                                    stage=stage,
                                                    reasoning_effort=pol.reasoning_effort)
                except ProviderError as e:
                    lat = self.clock() - t0
                    outcome = {"rate_limit": "rate_limited"}.get(e.kind, e.kind)
                    self._log_call(stage=stage, m=m, outcome=outcome, latency=lat, reason=str(e),
                                   stage_run_id=stage_run_id)
                    attempts.append({"model": m.id, "outcome": outcome, "reason": str(e)})
                    self._breaker_event(m, br.error(), stage)
                    if e.kind == "rate_limit" and rl_try < self.routing.rl_retries \
                            and br.state == "closed":
                        backoff = e.retry_after if e.retry_after is not None else \
                            min(self.routing.rl_max_s, self.routing.rl_base_s * 2 ** rl_try) \
                            * (0.5 + self.rand())
                        if backoff < deadline - self.clock():
                            await self.sleep(backoff)
                            continue
                    want_escalation = False  # provider error: failover, not escalation
                    break
                lat = self.clock() - t0
                self._breaker_event(m, br.success(), stage)
                cost, est = self.registry.cost(m, reply.tokens_in, reply.tokens_out)
                try:
                    data = _parse_json(reply.text) if json_mode else reply.text
                    if validate:
                        validate(data)
                except Exception as e:  # invalid output -> escalate
                    reason = f"invalid output: {type(e).__name__}: {str(e)[:200]}"
                    self._log_call(stage=stage, m=m, outcome="invalid", latency=lat,
                                   tin=reply.tokens_in, tout=reply.tokens_out, cost=cost, est=est,
                                   escalated_from=prev_model if escalations else None,
                                   reason=reason, stage_run_id=stage_run_id)
                    attempts.append({"model": m.id, "outcome": "invalid", "reason": reason})
                    if len(escalations) >= self.routing.max_escalations:
                        raise StageFallback(stage, f"max escalations reached ({reason})", attempts,
                                            pol.safe_fallback)
                    escalations.append({"from": m.id, "reason": reason})
                    self._note_escalation(stage)
                    prev_model = m.id
                    want_escalation = True
                    break
                self._log_call(stage=stage, m=m, outcome="ok", latency=lat, tin=reply.tokens_in,
                               tout=reply.tokens_out, cost=cost, est=est,
                               escalated_from=escalations[-1]["from"] if escalations else None,
                               reason=escalations[-1]["reason"] if escalations else pol.reason,
                               stage_run_id=stage_run_id)
                attempts.append({"model": m.id, "outcome": "ok"})
                payload = {"text": reply.text, "model_id": m.id, "provider": m.provider,
                           "json": json_mode, "tokens_in": reply.tokens_in,
                           "tokens_out": reply.tokens_out}
                self._cache_put(self._cache_key(stage, m, messages, json_mode, cache_key), stage,
                                m.id, payload)
                return CallResult(reply.text, data, m.id, m.provider, reply.tokens_in,
                                  reply.tokens_out, cost, est, lat, False, escalations, attempts)
        raise StageFallback(stage, "no model produced a usable answer", attempts,
                            pol.safe_fallback)

    def _guard_independence(self, stage: str, m: ModelSpec) -> None:
        """Last check before any request leaves: reserve the provider for this role."""
        never = set(self.routing.stage(stage).never_providers) if stage in self.routing.stages \
            else set()
        if m.provider in never:
            raise IndependenceViolation(f"{stage} may never use provider {m.provider}")
        if stage == EXAMINER:
            banned = self._reserved(BUILDER) | {p for p in [self.builder_primary_provider()] if p}
            if m.provider in banned:
                raise IndependenceViolation(f"examiner may not use builder provider {m.provider}")
            self._reserve(EXAMINER, m.provider)
        elif stage == BUILDER:
            if m.provider in self._reserved(EXAMINER):
                raise IndependenceViolation(f"builder may not use examiner provider {m.provider}")
            self._reserve(BUILDER, m.provider)

    def _from_cache(self, stage: str, hit: dict, stage_run_id: str | None) -> CallResult:
        m = self.registry.models.get(hit["model_id"])
        self._log_call(stage=stage, m=m, outcome="ok", cache_hit=True, reason="cache hit",
                       stage_run_id=stage_run_id)
        data = _parse_json(hit["text"]) if hit.get("json") else hit["text"]
        return CallResult(hit["text"], data, hit["model_id"], hit["provider"], 0, 0, 0.0, False,
                          0.0, True)
