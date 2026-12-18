"""Live smoke test of the bot GitHub provider: one repo, one issue, one commit, one tag.

uv run python scripts/git_smoke.py [repo-name]
Idempotent: re-running reuses the repo and the issue (hidden marker) and adds one commit.
Prints links only; never prints the token.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness import config  # noqa: E402
from harness.factory import gitprovider as gp  # noqa: E402


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "rehearsal-git-smoke"
    p = gp.make_provider()
    if not isinstance(p, gp.GitHubProvider):
        print(f"provider is {p.kind}, not github: check BOT_GITHUB_* in .env")
        return 2
    run_id = "smoke-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    repo = p.ensure_repo(name, "Delivery factory rehearsal: git provider smoke test (bot-made)")
    ws = config.VAR_DIR / "workspaces" / name
    p.init_workspace(ws, repo)
    issue = p.ensure_issue(repo, "smoke-1", "Smoke: bot repo, issue, commit and tag",
                           "Checks that the factory's bot identity can create a repo, an issue, "
                           "a commit that refers to it, and a release tag.")
    (ws / "README.md").write_text(
        f"# {name}\n\nRehearsal repo made by the delivery factory's bot account to test the git "
        "provider (repo, issue, commit, tag). Not a product.\n")
    (ws / "smoke.log").open("a").write(f"{run_id}\n")
    sha, committed = p.commit(ws, issue=issue.number, run_id=run_id, stage="smoke",
                              ledger_id="none-smoke")
    n_tags = len(p.git(ws, "tag", "-l", "v0.0.*").split())
    tag = f"v0.0.{n_tags + 1}"
    p.tag(ws, tag, f"smoke release {tag} ({run_id})")
    p.push(ws, ["main", f"refs/tags/{tag}"])

    # read back what GitHub recorded
    c = p._req("GET", f"/repos/{repo.owner}/{repo.name}/commits/{sha}").json()
    print(f"repo:    {repo.html_url}  (created now: {repo.created})")
    print(f"issue:   {issue.url}  (created now: {issue.created})")
    print(f"commit:  {repo.html_url}/commit/{sha}")
    print(f"tag:     {repo.html_url}/releases/tag/{tag}")
    print(f"message: {c['commit']['message'].splitlines()[0]}")
    print(f"author:  {c['commit']['author']['name']} (login {(c.get('author') or {}).get('login')})"
          f"  committer: {c['commit']['committer']['name']}"
          f" (login {(c.get('committer') or {}).get('login')})")
    cfg = (ws / ".git" / "config").read_text()
    print("token in .git/config:", p._token in cfg, "| origin:", p.git(ws, "remote", "get-url",
                                                                         "origin").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
