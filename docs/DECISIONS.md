# Decisions

Where docs/FACTORY_DESIGN.md is ambiguous or we deviate from it, the choice and the reason are
recorded here. Rule of thumb: pick the safer option.

| # | Date (UTC) | Topic | Decision | Reason |
|---|---|---|---|---|
| D1 | 2026-12-18 | Product repos | GitHub bot account (`BOT_GITHUB_*`), not a GitHub App; `PlainGitProvider` for the sandbox (`SIMHOURS_GIT_REMOTE`) | Bot set up and tested; an App adds setup time with no grading benefit |
| D2 | 2026-12-18 | Git credentials | Token only in the `git push` child's environment via GIT_ASKPASS; `credential.helper` cleared for the push; refuse to push to an origin URL with credentials; app and builder processes get an env without the token | Token must never reach URLs, files, logs or generated code |
| D3 | 2026-12-18 | Storage paths | Keep `var/` (DB, workspaces) instead of the spec's `state/`, `workspaces/`, `checks/`; `SIMHOURS_WORKDIR` will relocate everything for the sandbox | Existing runs, scripts and tests use `var/`; moving it buys nothing before run 1 |
| D4 | 2026-12-18 | Factory tables | `harness/factory/db.py` owns its own schema (stage_runs, model_calls, model_cache, factory_kv) in the same SQLite file; `harness/store.py` is not touched | Keeps the live kernel's store unchanged while the factory is built |
| D5 | 2026-12-18 | Builder/examiner independence | Enforced both ways, per product (else per run). The examiner never uses the builder's primary provider or any provider the builder has *tried*; the builder never falls back to a provider the examiner used. Providers are reserved before the request is sent. With only one reachable provider, the examiner gets no model and uses the template-based holdouts (spec §7 fallback) | "Even under fallback"; builder and examiner run in parallel, so reservation must precede the call |
| D6 | 2026-12-18 | Circuit breaker errors | Counts every provider error (429, 5xx, timeout and other 4xx such as 403 "no credits"), not only 429/5xx/timeout | A dead provider should stop being called; the only effect is routing to the fallback |
| D7 | 2026-12-18 | Event field names | Model usage is logged as `tok_in`/`tok_out` in events.jsonl (DB columns stay `tokens_in`/`tokens_out`) | The event log redacts any key containing "token"; renaming avoids loosening redaction |
| D8 | 2026-12-18 | Stage timeout | The stage timeout bounds the whole call, failovers and backoff included | Extraction must never take more than 8 s in total on the live path |
| D9 | 2026-12-18 | Unknown prices | Cost computed with `defaults.estimate_price_per_mtok` ($3 in / $15 out per 1M) and marked estimated; the budget uses the estimate | Over-estimating spend is the safe direction for a budget |
| D10 | 2026-12-18 | Gateway model tiers | Sim Hours gateway models get tiers from their name (flash/mini/lite/haiku -> fast+mid; pro/opus/large -> high+mid; else mid) | No metadata is promised; routing.yaml can override with a changelog reason |
| D11 | 2026-12-18 | Escalation pattern | The 3rd escalation of a stage within a run logs a `routing.change` suggestion; config is never edited automatically | Routing changes stay reviewed and carry a written reason |
