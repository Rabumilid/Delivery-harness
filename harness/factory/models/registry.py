"""Model registry (config/models.yaml) and routing policy (config/routing.yaml).

Only env variable NAMES are stored in config; values are resolved here at call time and never
logged. Sim Hours gateway models (SIMHOURS_MODEL_* env) are added automatically.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from harness import config

CONFIG_DIR = Path(os.environ.get("FACTORY_CONFIG_DIR", config.ROOT / "config"))
TIERS = ("high", "mid", "fast")


def setting(name: str) -> str:
    """Env first, then .env; stripped. Never logged."""
    from dotenv import dotenv_values
    val = os.environ.get(name)
    if val is None and config.DOTENV_PATH.exists():
        val = dotenv_values(config.DOTENV_PATH).get(name)
    return (val or "").strip()


MAKER_ALIASES = {"meta": "meta-llama", "gemini": "google", "mistral": "mistralai"}


def maker_of(model: str, provider: str, explicit: str = "") -> str:
    """Model maker (vendor), the independence unit for builder vs examiner: explicit config, else
    the vendor prefix of the model id ("deepseek/deepseek-v4-flash" -> "deepseek"), else the
    provider. Gateways (OpenRouter, Groq, NVIDIA) are NOT makers."""
    m = explicit or (model.split("/", 1)[0] if "/" in model else provider)
    m = m.lower().strip()
    return MAKER_ALIASES.get(m, m)


@dataclass
class ModelSpec:
    id: str                      # registry id (stable name used in routing.yaml)
    provider: str                # gateway / API provider (where the request goes)
    api: str                     # openai | anthropic | scripted
    model: str                   # model id sent to the API
    tiers: list[str]
    base_url_env: str = ""
    key_env: str = ""
    capabilities: dict[str, Any] = field(default_factory=dict)
    price_in: float | None = None   # USD per 1M input tokens
    price_out: float | None = None
    rpm: int = 30
    tpm: int | None = None       # tokens per minute (free-tier quota), None = unlimited
    rpd: int | None = None       # requests per day, None = unlimited
    maker: str = ""              # model vendor; derived when empty (see maker_of)

    def __post_init__(self) -> None:
        self.maker = maker_of(self.model, self.provider, self.maker)

    @property
    def paid(self) -> bool:
        """Unknown price counts as paid (the safe assumption for budget gates)."""
        return self.price_in is None or self.price_out is None or \
            self.price_in > 0 or self.price_out > 0

    @property
    def base_url(self) -> str:
        return setting(self.base_url_env) if self.base_url_env else ""

    @property
    def api_key(self) -> str:
        return setting(self.key_env) if self.key_env else ""

    def configured(self) -> bool:
        if self.api not in ("openai", "anthropic"):  # scripted / in-process providers
            return True
        return bool(self.base_url and self.api_key)


@dataclass
class Registry:
    models: dict[str, ModelSpec]
    disabled: dict[str, str] = field(default_factory=dict)   # id -> reason
    estimate_in: float = 3.0
    estimate_out: float = 15.0

    def cost(self, m: ModelSpec, tokens_in: int, tokens_out: int) -> tuple[float, bool]:
        """(USD, estimated). Unknown price -> defaults.estimate_price_per_mtok, estimated=True."""
        estimated = m.price_in is None or m.price_out is None
        pin = self.estimate_in if m.price_in is None else m.price_in
        pout = self.estimate_out if m.price_out is None else m.price_out
        return round((tokens_in * pin + tokens_out * pout) / 1_000_000, 6), estimated

    def in_tier(self, tier: str, provider: str | None = None) -> list[ModelSpec]:
        out = [m for m in self.models.values() if tier in m.tiers
               and (provider is None or m.provider == provider)]
        # cheapest first (unknown price sorts after known), then id for determinism
        return sorted(out, key=lambda m: (m.price_in is None, m.price_in or 0.0, m.id))


def _gateway_tier(model_id: str) -> list[str]:
    s = model_id.lower()
    if re.search(r"flash|mini|haiku|lite|nano|small|fast", s):
        return ["fast", "mid"]
    if re.search(r"opus|pro|large|ultra", s):
        return ["high", "mid"]
    return ["mid"]


def gateway_models() -> list[ModelSpec]:
    """Sim Hours sandbox gateway: one entry per configured base URL. The model id comes from
    SIMHOURS_MODEL_OPENAI_MODEL / SIMHOURS_MODEL_ANTHROPIC_MODEL when given (else 'default');
    more can be added after listing /models (add_listed)."""
    out: list[ModelSpec] = []
    if not setting("SIMHOURS_MODEL_API_KEY"):
        return out
    for api, env_base, env_model in (
            ("openai", "SIMHOURS_MODEL_OPENAI_BASE_URL", "SIMHOURS_MODEL_OPENAI_MODEL"),
            ("anthropic", "SIMHOURS_MODEL_ANTHROPIC_BASE_URL", "SIMHOURS_MODEL_ANTHROPIC_MODEL")):
        if setting(env_base):
            mid = setting(env_model) or "default"
            out.append(ModelSpec(id=f"simhours-{api}:{mid}", provider=f"simhours-{api}", api=api,
                                 model=mid, tiers=_gateway_tier(mid), base_url_env=env_base,
                                 key_env="SIMHOURS_MODEL_API_KEY",
                                 capabilities={"json_mode": api == "openai"}))
    return out


def load_registry(path: Path | None = None, *, include_gateway: bool = True,
                  include: Iterable[str] = ()) -> Registry:
    """include: ids of disabled models to load anyway (smoke tests of a shortlist)."""
    include = set(include)
    data = yaml.safe_load((path or CONFIG_DIR / "models.yaml").read_text()) or {}
    est = (data.get("defaults") or {}).get("estimate_price_per_mtok") or {}
    fetched = ((data.get("openrouter_prices") or {}).get("models") or {})
    models: dict[str, ModelSpec] = {}
    disabled: dict[str, str] = {}
    for mid, e in (data.get("models") or {}).items():
        if e.get("enabled", True) is False and mid not in include:
            disabled[mid] = str(e.get("disabled_reason") or "disabled")
            continue
        price = dict(e.get("price_per_mtok") or {})
        model = setting(e["model_env"]) if e.get("model_env") else ""
        model = model or e.get("model", mid)
        if model in fetched:   # generated OpenRouter prices fill unknown ones
            for k in ("input", "output"):
                if price.get(k) is None:
                    price[k] = fetched[model].get(k)
        tiers = [t for t in e.get("tiers", []) if t in TIERS]
        models[mid] = ModelSpec(
            id=mid, provider=e["provider"], api=e.get("api", "openai"),
            model=model, tiers=tiers, maker=str(e.get("maker") or ""),
            base_url_env=e.get("base_url_env", ""), key_env=e.get("key_env", ""),
            capabilities=e.get("capabilities") or {}, price_in=price.get("input"),
            price_out=price.get("output"), rpm=int(e.get("rpm", 30)),
            tpm=int(e["tpm"]) if e.get("tpm") else None,
            rpd=int(e["rpd"]) if e.get("rpd") else None)
    if include_gateway:
        for m in gateway_models():
            models.setdefault(m.id, m)
    return Registry(models=models, disabled=disabled, estimate_in=float(est.get("input", 3.0)),
                    estimate_out=float(est.get("output", 15.0)))


@dataclass
class StagePolicy:
    name: str
    chain: list[str]
    timeout_s: float
    reason: str
    safe_fallback: str | None = None
    exclude_builder_providers: bool = False
    reasoning_effort: str | None = None  # low | medium | high; sent where the model supports it
    escalate: list[str] = field(default_factory=list)   # tried first on invalid output
    never_providers: list[str] = field(default_factory=list)
    max_tokens: int = 4096
    attempt_timeout_s: float | None = None    # one model's share of timeout_s (leaves time to fail over)
    max_cost_per_call: float | None = None   # USD; a paid call estimated above this is skipped
    free_only: bool = False                  # never a paid model for this stage


@dataclass
class RoutingPolicy:
    stages: dict[str, StagePolicy]
    critical_stages: set[str]
    budget_usd: float
    budget_tokens: int
    kill_switch_file: Path
    fast_tier_from: float
    critical_only_from: float
    breaker_errors: int
    breaker_window_s: float
    breaker_open_s: float
    rl_retries: int
    rl_base_s: float
    rl_max_s: float
    max_escalations: int
    content_hash: str
    last_change_reason: str
    # paid-model layers (USD). run cap thresholds: free_only_from -> non-critical stages free only;
    # paid_core_only_from -> only paid_core_stages may pay; 1.0 -> no paid calls.
    weekly_usd: float = 3.0
    weekly_reserve_usd: float = 0.5
    free_only_from: float = 0.70
    paid_core_only_from: float = 0.90
    paid_critical_stages: set[str] = field(default_factory=lambda: {"builder", "mold_writer", "examiner"})
    paid_core_stages: set[str] = field(default_factory=lambda: {"builder", "mold_writer"})

    def stage(self, name: str) -> StagePolicy:
        if name not in self.stages:
            raise KeyError(f"no routing policy for stage {name!r}")
        return self.stages[name]


def load_routing(path: Path | None = None) -> RoutingPolicy:
    p = path or CONFIG_DIR / "routing.yaml"
    raw = p.read_text()
    data = yaml.safe_load(raw) or {}
    b = data.get("budget") or {}
    br = data.get("breaker") or {}
    rl = data.get("rate_limit") or {}
    rehearsal = setting("FACTORY_REHEARSAL") == "1"
    run_default = b.get("rehearsal_run_usd", 0.40) if rehearsal else b.get("run_usd", b.get("usd", 0.80))
    budget = float(setting("RUN_BUDGET_USD") or setting("SIMHOURS_BUDGET_USD") or run_default)
    ks = Path(b.get("kill_switch_file", "var/MODELS_OFF"))
    if not ks.is_absolute():
        ks = config.ROOT / ks
    default_effort = data.get("default_reasoning_effort")
    stages = {}
    for name, s in (data.get("stages") or {}).items():
        stages[name] = StagePolicy(name=name, chain=list(s["chain"]),
                                   timeout_s=float(s.get("timeout_s", 60)),
                                   reason=s.get("reason", ""), safe_fallback=s.get("safe_fallback"),
                                   exclude_builder_providers=bool(s.get("exclude_builder_providers")),
                                   reasoning_effort=s.get("reasoning_effort", default_effort),
                                   escalate=list(s.get("escalate") or []),
                                   never_providers=list(s.get("never_providers") or []),
                                   max_tokens=int(s.get("max_tokens", 4096)),
                                   attempt_timeout_s=(float(s["attempt_timeout_s"])
                                                      if s.get("attempt_timeout_s") else None),
                                   max_cost_per_call=(float(s["max_cost_per_call"])
                                                      if s.get("max_cost_per_call") is not None else None),
                                   free_only=bool(s.get("free_only")))
    changelog = data.get("changelog") or []
    return RoutingPolicy(
        stages=stages, critical_stages=set(data.get("critical_stages") or []), budget_usd=budget,
        budget_tokens=int(setting("FACTORY_BUDGET_TOKENS") or b.get("tokens", 3_000_000)),
        kill_switch_file=ks, fast_tier_from=float(b.get("fast_tier_from", 0.7)),
        critical_only_from=float(b.get("critical_only_from", 0.9)),
        breaker_errors=int(br.get("errors", 3)), breaker_window_s=float(br.get("window_s", 60)),
        breaker_open_s=float(br.get("open_s", 120)), rl_retries=int(rl.get("retries", 2)),
        rl_base_s=float(rl.get("base_s", 1.0)), rl_max_s=float(rl.get("max_s", 20.0)),
        max_escalations=int(data.get("max_escalations", 2)),
        content_hash=hashlib.sha256(raw.encode()).hexdigest()[:16],
        last_change_reason=(changelog[-1].get("reason", "") if changelog else ""),
        weekly_usd=float(setting("OPENROUTER_WEEKLY_BUDGET_USD") or b.get("weekly_usd", 3.0)),
        weekly_reserve_usd=float(b.get("weekly_reserve_usd", 0.5)),
        free_only_from=float(b.get("free_only_from", 0.70)),
        paid_core_only_from=float(b.get("paid_core_only_from", 0.90)),
        paid_critical_stages=set(b.get("paid_critical_stages") or ["builder", "mold_writer", "examiner"]),
        paid_core_stages=set(b.get("paid_core_stages") or ["builder", "mold_writer"]))
