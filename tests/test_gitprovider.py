"""Git providers: idempotent repos/issues (mocked GitHub API), real local commits/tags/pushes,
bot identity on every commit, and the token never written anywhere."""
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from harness.factory import gitprovider as gp

BOT = gp.Identity("factory-bot", "123+factory-bot@users.noreply.github.com")
TOKEN = "ghp_TESTTOKEN_never_leak_0123456789"


@pytest.fixture(autouse=True)
def _events_to_tmp(tmp_path, monkeypatch):
    from harness import config
    monkeypatch.setattr(config, "EVENTS_PATH", tmp_path / "events.jsonl")


class FakeGitHub:
    def __init__(self):
        self.repos: dict[str, dict] = {}
        self.issues: list[dict] = []
        self.calls: list[tuple[str, str]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == f"Bearer {TOKEN}"
        path, m = req.url.path, req.method
        self.calls.append((m, path))
        if m == "GET" and path.startswith("/repos/bot/") and path.count("/") == 3:
            name = path.rsplit("/", 1)[1]
            return httpx.Response(200, json=self.repos[name]) if name in self.repos \
                else httpx.Response(404, json={"message": "Not Found"})
        if m == "POST" and path == "/user/repos":
            body = json.loads(req.content)
            assert body["private"] is False
            name = body["name"]
            self.repos[name] = {"name": name, "owner": {"login": "bot"},
                                "html_url": f"https://github.com/bot/{name}",
                                "clone_url": f"https://github.com/bot/{name}.git"}
            return httpx.Response(201, json=self.repos[name])
        if path.endswith("/issues") and m == "GET":
            page = int(req.url.params.get("page", "1"))
            return httpx.Response(200, json=self.issues if page == 1 else [])
        if path.endswith("/issues") and m == "POST":
            body = json.loads(req.content)
            n = len(self.issues) + 1
            it = {"number": n, "html_url": f"https://github.com/bot/x/issues/{n}", **body}
            self.issues.append(it)
            return httpx.Response(201, json=it)
        return httpx.Response(500, json={"message": f"unexpected {m} {path}"})


def _github(fake: FakeGitHub) -> gp.GitHubProvider:
    return gp.GitHubProvider(TOKEN, "bot", BOT, transport=httpx.MockTransport(fake.handler))


def test_commit_message_format():
    assert gp.commit_message(7, "run-1", "implement", "L12") == \
        "Refs #7 · run run-1 · stage implement · ledger L12\n"
    assert gp.commit_message(None, "r", "mold", "L1", body="why").startswith("run r · stage mold")


def test_ensure_repo_gets_first_then_creates_once():
    fake = FakeGitHub()
    p = _github(fake)
    a = p.ensure_repo("prod-1", "desc")
    b = p.ensure_repo("prod-1", "desc")
    assert a.created and not b.created
    assert [c for c in fake.calls if c[0] == "POST"] == [("POST", "/user/repos")]
    assert fake.calls[0] == ("GET", "/repos/bot/prod-1")  # GET before any POST
    assert "@" not in a.remote_url and TOKEN not in a.remote_url


def test_ensure_issue_idempotent_by_hidden_marker_and_ignores_prs():
    fake = FakeGitHub()
    fake.issues.append({"number": 1, "html_url": "u1", "pull_request": {},
                        "body": gp.marker("plan-2")})  # a PR with the marker is not the issue
    p = _github(fake)
    repo = p.ensure_repo("prod-1")
    i1 = p.ensure_issue(repo, "plan-2", "Build facts", "body text")
    assert i1.created and gp.marker("plan-2") in fake.issues[-1]["body"]
    # a fresh provider (new process) finds it by the marker, no second POST
    i2 = _github(fake).ensure_issue(repo, "plan-2", "Build facts", "body text")
    assert (i2.number, i2.created) == (i1.number, False)
    assert sum(1 for c in fake.calls if c == ("POST", "/repos/bot/prod-1/issues")) == 1


def test_bad_names_refused():
    p = _github(FakeGitHub())
    with pytest.raises(gp.GitProviderError):
        p.ensure_repo("../etc")
    with pytest.raises(gp.GitProviderError):
        gp.marker("bad id -->")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_plain_provider_commit_tag_push_with_bot_identity(tmp_path):
    remote = tmp_path / "remotes" / "{name}.git"
    bare = tmp_path / "remotes" / "prod-1.git"
    bare.parent.mkdir()
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    p = gp.PlainGitProvider(str(remote), BOT)
    repo = p.ensure_repo("prod-1")
    ws = tmp_path / "ws"
    p.init_workspace(ws, repo)
    issue = p.ensure_issue(repo, "plan-1", "Implement facts", "do it", workspace=ws)
    again = p.ensure_issue(repo, "plan-1", "Implement facts", "do it", workspace=ws)
    assert (issue.number, again.number, again.created) == (1, 1, False)
    (ws / "pack").mkdir()
    (ws / "pack" / "facts.py").write_text("X = 1\n")
    sha, committed = p.commit(ws, issue=issue.number, run_id="run-9", stage="implement",
                              ledger_id="L3")
    assert committed
    assert p.commit(ws, issue=1, run_id="run-9", stage="implement", ledger_id="L3") == (sha, False)
    p.tag(ws, "v1.0.0", "release 1.0.0")
    p.tag(ws, "v1.0.0")  # idempotent at HEAD
    p.push(ws, ["main", "refs/tags/v1.0.0"])
    fmt = _git(bare, "log", "-1", "--format=%an|%ae|%cn|%ce|%s", "main")
    assert fmt == f"{BOT.name}|{BOT.email}|{BOT.name}|{BOT.email}|" \
                  "Refs #1 · run run-9 · stage implement · ledger L3"
    assert _git(bare, "rev-parse", "v1.0.0^{}") == sha


def test_github_push_uses_askpass_only_and_leaves_no_token(tmp_path, monkeypatch):
    """Push to a local 'origin' through GitHubProvider: the askpass env is set for that child only,
    nothing in .git/config, the workspace or the parent environment carries the token."""
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    p = _github(FakeGitHub())
    seen: list[dict] = []
    real_run = subprocess.run

    def spy(cmd, *a, **kw):
        if cmd[:1] == ["git"] and "push" in cmd:
            seen.append(kw.get("env") or {})
            askpass = Path(kw["env"]["GIT_ASKPASS"])
            body = askpass.read_text()
            assert TOKEN not in body
            out = real_run([str(askpass), "Password for 'https://github.com':"], env=kw["env"],
                           capture_output=True, text=True).stdout.strip()
            assert out == TOKEN
            assert "credential.helper=" in cmd
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(gp.subprocess, "run", spy)
    repo = gp.RepoRef("bot", "x", "https://github.com/bot/x", str(bare))
    ws = tmp_path / "ws"
    p.init_workspace(ws, repo)
    (ws / "a.txt").write_text("a\n")
    p.commit(ws, issue=1, run_id="r", stage="s", ledger_id="L")
    p.push(ws, ["main"])
    assert seen and seen[0]["FACTORY_GIT_ASKPASS_TOKEN"] == TOKEN
    for f in ws.rglob("*"):
        if f.is_file():
            assert TOKEN.encode() not in f.read_bytes(), f
    assert not Path(seen[0]["GIT_ASKPASS"]).parent.exists()  # askpass dir removed after push


def test_push_refuses_credentials_in_origin(tmp_path):
    p = _github(FakeGitHub())
    ws = tmp_path / "ws"
    p.init_workspace(ws, gp.RepoRef("bot", "x", "", "https://user:pw@github.com/bot/x.git"))
    with pytest.raises(gp.GitProviderError, match="credentials"):
        p.push(ws, ["main"])


def test_errors_are_scrubbed():
    p = _github(FakeGitHub())
    assert TOKEN not in p._scrub(f"fatal: token {TOKEN} rejected")


def test_child_env_drops_bot_token():
    env = gp.child_env({"BOT_GITHUB_TOKEN": TOKEN, "PATH": "/bin", "GH_TOKEN": "x"})
    assert env == {"PATH": "/bin"}
