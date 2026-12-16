"""Start a new app version for a product and switch the route to it (used during a review hold).

Usage: uv run python scripts/redeploy.py <product_id> <version>
"""
import asyncio
import sys

sys.path.insert(0, ".")
from harness import events, router, versions  # noqa: E402


async def main(pid: str, version: str) -> None:
    port = await versions.start(pid, version)
    prev = router.switch(pid, version, port)
    events.log("release", action="redeploy", product_id=pid, from_version=prev, to_version=version)
    print(f"{pid}: {prev} -> {version} on port {port}")


asyncio.run(main(sys.argv[1], sys.argv[2]))
