"""Preflight for a live Sim Hours run: prints settings and checks, never secret values.
Usage: .venv/bin/python scripts/preflight.py   (exit 1 if a required item is wrong)"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import config  # noqa: E402  (loads .env into the environment)


def main() -> int:
    from harness.factory.gitprovider import GitHubProvider, make_provider
    from harness.factory.models.registry import load_registry, load_routing
    bad: list[str] = []

    def check(ok: bool, label: str, required: bool = True) -> None:
        print(f"[{'ok' if ok else ('FAIL' if required else 'warn')}] {label}")
        if required and not ok:
            bad.append(label)
    env = os.environ.get
    check(env("FACTORY_MODE") == "1", "FACTORY_MODE=1 (orders go through the factory)")
    hold = env("HOLD_RELEASE")
    check(hold in ("0", "1"), "HOLD_RELEASE set: " + ("1 (review hold, auto-release at "
          f"{env('HOLD_AUTO_FRACTION', '0.6')} of remaining time)" if hold == "1" else
          "0 (release as soon as the gate decides; owner decision for run 2)" if hold == "0" else "missing"))
    check(env("RUN_BUDGET_USD") == "0.80", f"RUN_BUDGET_USD=0.80 (now {env('RUN_BUDGET_USD')!r})")
    check(env("FACTORY_REHEARSAL") != "1", "FACTORY_REHEARSAL not set (rehearsal budget off)")
    print("[info] model cache: " + ("off" if env("FACTORY_MODEL_CACHE") == "0" else "on"))
    check(env("FACTORY_PUSH", "1") != "0", "FACTORY_PUSH not 0 (product + checks repos pushed by the bot)")
    check(not env("SIMHOURS_GIT_REMOTE"), "SIMHOURS_GIT_REMOTE not set (GitHub bot, not the sandbox remote)")
    git = make_provider()
    check(isinstance(git, GitHubProvider), f"git provider: {type(git).__name__} (owner {env('BOT_GITHUB_OWNER')})")
    check(bool(config.simhours_secret()) or all(config.relay_settings()), "Sim Hours secret or relay settings present")
    check(all(config.relay_settings()), "relay settings present (relay transport)", False)
    reg, rt = load_registry(), load_routing()
    loaded = list(reg.models.values())          # disabled models are not loaded
    check(bool(loaded) and not any(m.api == "scripted" for m in loaded),
          f"real models only: {', '.join(m.id for m in loaded)} (disabled: {', '.join(reg.disabled) or 'none'})")
    check((config.VAR_DIR / "MODELS_OFF").exists() is False, "kill switch var/MODELS_OFF absent (models allowed)")
    check(not config.RUN_LOCK.exists(), "no run lock yet (it is set when the order arrives)", False)
    print("\n" + ("READY" if not bad else "NOT READY: " + "; ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
