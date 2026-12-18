"""Build a world profile from saved notes (offline).

uv run python scripts/build_profile.py --order halden-order-1 \
    --world notes/worlds/halden-order-1 --samples notes/payload_samples --policy notes/policy \
    --out notes/profiles/halden-order-1
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.factory.profile.classify import classify_all  # noqa: E402
from harness.factory.profile.probe import observations_from_samples  # noqa: E402
from harness.factory.profile.profiler import (build_profile, load_policy_pages,  # noqa: E402
                                               write_profile)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", required=True)
    ap.add_argument("--world", required=True, help="dir with view.json and world_tools.json")
    ap.add_argument("--samples", default="notes/payload_samples")
    ap.add_argument("--policy", default="notes/policy")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    world = Path(a.world)
    view = json.loads((world / "view.json").read_text())
    tools_doc = json.loads((world / "world_tools.json").read_text())
    tools = classify_all(tools_doc)
    obs = observations_from_samples(Path(a.samples), {t.name for t in tools})
    prof = build_profile(a.order, view, tools_doc, obs, load_policy_pages(Path(a.policy)),
                         tools=tools)
    for f in write_profile(prof, Path(a.out), tools_doc):
        print(f)
    print(f"tools {len(prof.tools)}, fields {len(prof.schema_map)}, personas "
          f"{len(prof.view.personas)}, kinds {[k.name for k in prof.view.kinds]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
