"""One real smoke call per enabled model: "Reply with OK", JSON mode on.

uv run python scripts/smoke_models.py [reasoning_effort]   (default: low; "none" sends nothing)
reasoning_effort is sent only to models whose capabilities allow it. Disabled models are listed.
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


async def main() -> int:
    effort = (sys.argv[1] if len(sys.argv) > 1 else "low")
    effort = None if effort == "none" else effort
    reg = load_registry()
    router = ModelRouter(reg, load_routing(), default_providers(), run_id="smoke")
    providers = default_providers()
    rows = []
    for m in reg.models.values():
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
        cost, est = reg.cost(m, r.tokens_in, r.tokens_out)
        try:
            d = _parse_json(r.text)
            json_ok = isinstance(d, dict) and str(d.get("reply", "")).strip().upper() == "OK"
        except (ValueError, TypeError):
            json_ok = False
        router._log_call(stage="smoke", m=m, outcome="ok" if json_ok else "invalid", latency=lat,
                         tin=r.tokens_in, tout=r.tokens_out, cost=cost, est=est,
                         reason=f"smoke: reply with OK (reasoning_effort={effort})")
        rows.append((m.id, m.provider, f"ok (reported model {r.model_reported or '?'})",
                     f"{lat:.2f}s", f"{r.tokens_in}/{r.tokens_out}",
                     f"${cost:.6f}{' (estimated)' if est else ''}", "yes" if json_ok else
                     f"no: {r.text[:80]!r}"))
    print("| model | provider | result | latency | tokens in/out | cost | JSON mode |")
    print("|---|---|---|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    for mid, why in reg.disabled.items():
        print(f"| {mid} | - | disabled: {why} | | | | |")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
