"""Print the OpenRouter key's spend and remaining credit (no secret values). Exit 2 if the
remaining credit is below the floor (default 2.50 USD: tonight's paid testing must stop)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import config  # noqa: E402,F401  (loads .env)


async def main() -> int:
    from harness.factory.models.openrouter import key_usage
    floor = float(sys.argv[1]) if len(sys.argv) > 1 else 2.50
    d = await key_usage()
    data = d.get("data", d) if isinstance(d, dict) else {}
    usage, limit = data.get("usage"), data.get("limit")
    remaining = data.get("limit_remaining")
    if remaining is None and limit is not None and usage is not None:
        remaining = float(limit) - float(usage)
    print(json.dumps({"usage_usd": usage, "limit_usd": limit, "remaining_usd": remaining, "floor_usd": floor}))
    return 2 if remaining is not None and float(remaining) < floor else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
