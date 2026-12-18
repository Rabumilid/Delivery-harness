# Decisions

Where docs/FACTORY_DESIGN.md is ambiguous or we deviate from it, the choice and the reason are
recorded here. Rule of thumb: pick the safer option.

| # | Date (UTC) | Topic | Decision | Reason |
|---|---|---|---|---|
| D1 | 2026-12-18 | Product repos | GitHub bot account (`BOT_GITHUB_*`), not a GitHub App; `PlainGitProvider` for the sandbox (`SIMHOURS_GIT_REMOTE`) | Bot set up and tested; an App adds setup time with no grading benefit |
| D2 | 2026-12-18 | Git credentials | Token only in the `git push` child's environment via GIT_ASKPASS; `credential.helper` cleared for the push; refuse to push to an origin URL with credentials; app and builder processes get an env without the token | Token must never reach URLs, files, logs or generated code |
| D3 | 2026-12-18 | Storage paths | Keep `var/` (DB, workspaces) instead of the spec's `state/`, `workspaces/`, `checks/`; `SIMHOURS_WORKDIR` will relocate everything for the sandbox | Existing runs, scripts and tests use `var/`; moving it buys nothing before run 1 |
