# Delivery factory (DRAFT README, 2026-12-19; replaces the Halden-only README when final)

A Sim Hours *Factory contract v1* front door plus a **factory** that turns a client's order and
interviews into a working product: a domain-agnostic **kernel** (`harness/kernel/`) runs a generated
**domain pack** (`mold.yaml` + `pack/`), written by agents in `harness/factory/agents/` and released
only through a gate (`harness/factory/gate.py`). Design: [DESIGN.md](DESIGN.md). Claims and gaps:
[CLAIMS.md](CLAIMS.md). Run history: `NOTES.md`, `docs/OVERNIGHT_LOG.md`.

## Start

```
uv sync                                   # or: python -m venv .venv && pip install -e .
cp .env.example .env                      # fill in keys; never commit .env
.venv/bin/python -m pytest -q -m "not slow"   # fast suite (~1 min); drop -m for the full suite

export FACTORY_MODE=1 HOLD_RELEASE=1 RUN_BUDGET_USD=0.80
.venv/bin/python scripts/preflight.py && ./scripts/run_front_door.sh   # front door + relay
.venv/bin/python scripts/watch.py 15      # progress: order, stage, ledger, spend, deliveries
./scripts/release.sh                      # release a version held for review
```

Offline rehearsal (real models, local repos, no Sim Hours):
`.venv/bin/python scripts/rehearse.py --profile tests/fixtures/worlds/boxdesk/profile/world_profile.json --answers tests/fixtures/worlds/boxdesk/answers.jsonl --budget 0.15 --shift tests/fixtures/worlds/boxdesk/shift.json --change tests/fixtures/worlds/boxdesk/change.txt`

Evidence files (ledger, conversations, deliveries, RELEASES.md, RESULTS.md):
`.venv/bin/python scripts/evidence.py --out evidence/`

Container: `docker build --platform linux/amd64 -t delivery-factory .` then
`docker run -e PORT=8080 -e SIMHOURS_WORKDIR=/work ... delivery-factory serve`
(see `scripts/docker_entry.sh` for the `SIMHOURS_*` variables it maps).

## Registered harnesses and models

Every stage is routed by `config/routing.yaml` (reasons and change log inside); models are listed
in `config/models.yaml`. All stages use the built-in harness (our own agent loop); no external
coding CLI is required.

| Stage | Primary | Fallback | Why |
|---|---|---|---|
| intake / discovery | gemini-3.5-flash-lite / gemini-3.8-flash (free) | OpenRouter z-ai/glm-5.3-flash | short structured output |
| mold writer | OpenRouter deepseek/deepseek-v4-flash | deepseek-v4-pro (escalation), Gemini | errors spread everywhere |
| builder | OpenRouter deepseek/deepseek-v4-flash | deepseek-v4-pro after 2 failed attempts | code correctness |
| examiner | Groq openai/gpt-oss-120b (free) | OpenRouter qwen/qwen3.7-flash | a different maker from the builder (enforced) |
| extraction (shift) | keywords | — | determinism and cost |
| planner, critic, gate, deployer | code, no model | — | — |

Disabled: xAI grok-4.7 (no credits), NVIDIA llama-3.3-70b (HTTP 410 Gone), Groq llama-3.1-8b.

## Credits

- Code written with Claude Code (Anthropic), steered by the repo owner: architecture brief,
  `docs/FACTORY_DESIGN.md`, routing and budget policy, review of every step, all test runs on
  run days, and the Sim Hours runs themselves.
- **Owner: mark your own parts here before submission** (e.g. design decisions, run-day
  operation, debriefs, the Halden discovery interviews).
- Python libraries: see `pyproject.toml` (FastAPI, uvicorn, httpx, pydantic, PyYAML, pytest).
