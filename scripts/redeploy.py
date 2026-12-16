"""Deploy the current code as a NEW app version behind the router (safe during a run: the front
door and relay are not touched). The version is always the next patch of the LIVE route
(1.1.0 -> 1.1.1), so a change order's version line is never rolled back.

Usage: uv run python scripts/redeploy.py <product_id>
"""
import asyncio
import sys

sys.path.insert(0, ".")
from harness import events, router, versions  # noqa: E402


def next_patch(v: str) -> str:
    a, b, c = (int(x) for x in v.split("."))
    return f"{a}.{b}.{c + 1}"


async def main(pid: str) -> None:
    route = router.get(pid)
    if not route:
        sys.exit(f"no live route for {pid}")
    version = next_patch(route["version"])
    port = await versions.start(pid, version)
    prev = router.switch(pid, version, port)
    events.log("release", action="redeploy", product_id=pid, from_version=prev, to_version=version)
    print(f"{pid}: {prev} -> {version} on port {port}")


if len(sys.argv) != 2:
    sys.exit(__doc__)
asyncio.run(main(sys.argv[1]))
