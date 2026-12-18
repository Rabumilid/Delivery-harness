"""Try examiner models on real one-rule prompts from a product repo (no orchestrator, no checks
written). Prints per model: rules tried, usable rows, dropped rows, latency, tokens, cost.

    .venv/bin/python scripts/try_examiner.py --repo var/rehearsal/repos/<product> \
        [--profile notes/profiles/halden-order-1/world_profile.json] [--models groq-examiner,or-qwen3.7-flash] [--rules 3]

Paid models are skipped when the OpenRouter key's remaining credit is below the floor (2.50)."""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.factory.agents.examiner import ROW_SYSTEM, _order, parse_rows, rule_user  # noqa: E402
from harness.factory.agents.shapes import result_skeleton  # noqa: E402
from harness.factory.models.providers import ProviderError, default_providers  # noqa: E402
from harness.factory.models.registry import load_registry  # noqa: E402
from harness.factory.models.router import _parse_json  # noqa: E402
from harness.factory.profile.models import WorldProfile  # noqa: E402
from harness.kernel.mold import load_mold  # noqa: E402


async def main() -> int:
    import yaml
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--profile", default=str(ROOT / "notes/profiles/halden-order-1/world_profile.json"))
    ap.add_argument("--models", default="groq-examiner,or-qwen3.7-flash")
    ap.add_argument("--rules", type=int, default=3)
    a = ap.parse_args()
    repo = Path(a.repo)
    m = load_mold(repo / "mold.yaml")
    man = yaml.safe_load((repo / "pack" / "manifest.yaml").read_text()) or {}
    prof = WorldProfile.model_validate(json.loads(Path(a.profile).read_text()))
    skel = {b["tool"]: result_skeleton(prof, b["tool"]) for b in (man.get("reads") or {}).values()}
    rules = {r.id: r for r in m.rules}
    ids = _order(m, set(rules))[: a.rules]
    want = set(a.models.split(","))
    reg = load_registry(include=want)
    providers = default_providers()
    paid_ok = subprocess.run([sys.executable, str(ROOT / "scripts/or_credit.py")],
                             capture_output=True).returncode == 0
    print(f"rules: {', '.join(ids)}   paid calls allowed: {paid_ok}")
    for mid in a.models.split(","):
        spec = reg.models.get(mid)
        if spec is None:
            print(f"{mid}: not in the registry / disabled")
            continue
        if spec.paid and not paid_ok:
            print(f"{mid}: skipped (OpenRouter credit below the floor)")
            continue
        for rid in ids:
            user = rule_user(m, rules[rid], man, skel)
            t0 = time.monotonic()
            try:
                r = await providers[spec.api].complete(
                    spec, [{"role": "system", "content": ROW_SYSTEM}, {"role": "user", "content": user}],
                    json_mode=True, timeout_s=60, max_tokens=2000, stage="examiner",
                    reasoning_effort="low" if spec.capabilities.get("reasoning_effort") else None)
            except ProviderError as e:
                print(f"{mid:18} {rid:22} ERROR {e.kind}: {str(e)[:160]}")
                continue
            lat = time.monotonic() - t0
            try:
                good, dropped = parse_rows(_parse_json(r.text), rid, m, man, skel)
                res = f"rows {len(good)} dropped {len(dropped)}" + (
                    f" ({'; '.join(p for d in dropped[:2] for p in d['problems'][:1])[:140]})" if dropped else "")
            except Exception as e:   # noqa: BLE001
                res = f"unparsable: {type(e).__name__} {str(e)[:100]} | {r.text[:80]!r}"
            cost = reg.cost(spec, r.tokens_in, r.tokens_out)[0] if spec.paid else 0.0
            print(f"{mid:18} {rid:22} {lat:5.1f}s in {r.tokens_in:5} out {r.tokens_out:5} ${cost:.5f}  {res}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
