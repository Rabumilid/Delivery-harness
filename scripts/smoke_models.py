"""One real smoke call per enabled model: "Reply with OK", JSON mode on.

uv run python scripts/smoke_models.py [reasoning_effort] [--models a,b] [--include-disabled]
  reasoning_effort: default low; "none" sends nothing. Sent only where capabilities allow it.
  --models a,b        only these registry ids (disabled ones included, e.g. a shortlist)
  --include-disabled  also call disabled models
OpenRouter models first refresh the price cache (6 h) and reconcile weekly spend afterwards.
A paid call is refused if its estimated max cost would pass the weekly cap minus the reserve.
Prints model, latency, tokens, cost and whether JSON mode worked. Each call is recorded as a
model.call event and a model_calls row (stage "smoke", run_id "smoke"). Never prints keys.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.factory.models.providers import ProviderError, default_providers  # noqa: E402
from harness.factory.models.registry import load_registry, load_routing  # noqa: E402
from harness.factory.models.router import ModelRouter, _parse_json  # noqa: E402

MESSAGES = [{"role": "system", "content": "You reply with a single JSON object."},
            {"role": "user", "content": 'Reply with OK, as {"reply": "OK"}.'}]


def _args(argv: list[str]) -> tuple[str | None, set[str] | None, bool]:
    effort, only, all_disabled = "low", None, False
    it = iter(argv)
    for a in it:
        if a == "--models":
            only = {x.strip() for x in next(it, "").split(",") if x.strip()}
        elif a.startswith("--models="):
            only = {x.strip() for x in a.split("=", 1)[1].split(",") if x.strip()}
        elif a == "--include-disabled":
            all_disabled = True
        else:
            effort = a
    return (None if effort == "none" else effort), only, all_disabled


async def main() -> int:
    effort, only, all_disabled = _args(sys.argv[1:])
    import yaml
    from harness.factory.models import openrouter
    raw = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "models.yaml")
                         .read_text()).get("models") or {}
    include = set(raw) if all_disabled else (only or set())
    if any((raw.get(i) or {}).get("provider") == "openrouter" for i in include | set(raw)):
        await openrouter.refresh_prices()
    reg = load_registry(include=include)
    router = ModelRouter(reg, load_routing(), default_providers(), run_id="smoke")
    providers = default_providers()
    if any(m.provider == "openrouter" for m in reg.models.values()):
        await openrouter.reconcile(router)   # know this week's spend before any paid call
    rows = []
    for m in reg.models.values():
        if only is not None and m.id not in only:
            continue
        if m.paid:
            est_max, _ = reg.cost(m, 60, 512)
            if router.spent_week_usd() + est_max > router.weekly_spendable():
                rows.append((m.id, m.provider, "skipped: would touch the weekly reserve",
                             "", "", "", ""))
                continue
        if not m.configured():
            rows.append((m.id, m.provider, "not configured", "", "", "", ""))
            continue
        t0 = time.monotonic()
        try:
            r = await providers[m.api].complete(m, MESSAGES, json_mode=True, timeout_s=60,
                                                max_tokens=512, stage="smoke",
                                                reasoning_effort=effort
                                                if m.capabilities.get("reasoning_effort") else None)
        except ProviderError as e:
            lat = time.monotonic() - t0
            router._log_call(stage="smoke", m=m, outcome=e.kind, latency=lat, reason=str(e))
            rows.append((m.id, m.provider, f"ERROR {e.kind}: {e}", f"{lat:.2f}s", "", "", ""))
            continue
        lat = time.monotonic() - t0
        cost, est = (round(r.cost_usd, 8), False) if r.cost_usd is not None else \
            reg.cost(m, r.tokens_in, r.tokens_out)
        try:
            d = _parse_json(r.text)
            json_ok = isinstance(d, dict) and str(d.get("reply", "")).strip().upper() == "OK"
        except (ValueError, TypeError):
            json_ok = False
        router._log_call(stage="smoke", m=m, outcome="ok" if json_ok else "invalid", latency=lat,
                         tin=r.tokens_in, tout=r.tokens_out, cost=cost, est=est,
                         reason=f"smoke: reply with OK (reasoning_effort={effort})")
        rows.append((m.id, f"{m.provider}/{m.maker}", f"ok (reported model {r.model_reported or '?'})",
                     f"{lat:.2f}s", f"{r.tokens_in}/{r.tokens_out}",
                     f"${cost:.6f}{' (estimated)' if est else ''}", "yes" if json_ok else
                     f"no: {r.text[:80]!r}"))
    print("| model | provider | result | latency | tokens in/out | cost | JSON mode |")
    print("|---|---|---|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    for mid, why in reg.disabled.items():
        if only is None:
            print(f"| {mid} | - | disabled: {why} | | | | |")
    if any(m.provider == "openrouter" for m in reg.models.values()):
        st = await openrouter.reconcile(router)
        print(f"\nOpenRouter week: remote {st.get('remote_week_usd')} USD, local+remote max "
              f"{st['week_usd']} of {st['week_cap']} USD spendable (reserve kept)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
