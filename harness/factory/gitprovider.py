"""Git providers for product repos: where the factory keeps each product's code, issues and tags.

GitHubProvider  - the bot account (BOT_GITHUB_*). Repos via POST /user/repos (public, idempotent),
                  issues carry a hidden plan-item marker, push over https with GIT_ASKPASS.
PlainGitProvider - the sandbox (SIMHOURS_GIT_REMOTE): plain git remote, issues kept as a JSON file
                  in the repo (plan/issues.json) with the same markers.

Token rules: the token is never written into a remote URL, git config, a file, a log line or an
exception message. It reaches only the `git push` child process, as an environment variable the
askpass script echoes. Every commit is authored AND committed as BOT_GIT_NAME <BOT_GIT_EMAIL>
(the bot blocks pushes that expose any other email).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from harness import events

MARKER_FMT = "<!-- plan-item:{id} -->"
_MARKER_RE = re.compile(r"<!-- plan-item:([A-Za-z0-9_.:\-]+) -->")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
_ASKPASS_TOKEN_VAR = "FACTORY_GIT_ASKPASS_TOKEN"
_ASKPASS_USER_VAR = "FACTORY_GIT_ASKPASS_USER"

# Environment names that never pass to a child the factory starts (builder agent, app versions).
SECRET_ENV_NAMES = ("BOT_GITHUB_TOKEN", _ASKPASS_TOKEN_VAR, "GITHUB_TOKEN", "GH_TOKEN")


class GitProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class Identity:
    name: str
    email: str


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str
    html_url: str
    remote_url: str  # never carries credentials
    created: bool = False


@dataclass(frozen=True)
class IssueRef:
    number: int
    url: str
    plan_item: str
    created: bool = False


def commit_message(issue: int | None, run_id: str, stage: str, ledger_id: str,
                   body: str = "") -> str:
    """'Refs #<issue> · run <run_id> · stage <stage> · ledger <ledger_id>' (+ optional body)."""
    head = f"run {run_id} · stage {stage} · ledger {ledger_id}"
    if issue is not None:
        head = f"Refs #{int(issue)} · {head}"
    return head + (f"\n\n{body.strip()}\n" if body.strip() else "\n")


def marker(plan_item: str) -> str:
    if not _MARKER_RE.fullmatch(MARKER_FMT.format(id=plan_item)):
        raise GitProviderError(f"bad plan item id {plan_item!r}")
    return MARKER_FMT.format(id=plan_item)


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the environment without the git/bot secrets (for builder and app processes)."""
    env = dict(os.environ if base is None else base)
    for k in SECRET_ENV_NAMES:
        env.pop(k, None)
    return env


class _GitBase:
    """Local git work shared by both providers. Subclasses decide how to push and keep issues."""

    def __init__(self, identity: Identity, secrets: tuple[str, ...] = ()):
        if not identity.name or not identity.email:
            raise GitProviderError("git identity needs a name and an email")
        self.identity = identity
        self._secrets = tuple(s for s in secrets if s)

    # -- helpers ------------------------------------------------------------------------------
    def _scrub(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, "***")
        return text

    def _git_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = child_env()
        env.update({
            "GIT_AUTHOR_NAME": self.identity.name, "GIT_AUTHOR_EMAIL": self.identity.email,
            "GIT_COMMITTER_NAME": self.identity.name, "GIT_COMMITTER_EMAIL": self.identity.email,
            "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
        })
        env.pop("GIT_ASKPASS", None)
        env.pop("SSH_ASKPASS", None)
        if extra:
            env.update(extra)
        return env

    def _git_config_args(self) -> list[str]:
        return ["-c", f"user.name={self.identity.name}", "-c", f"user.email={self.identity.email}",
                "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]

    def git(self, workspace: Path, *args: str, extra_env: dict[str, str] | None = None,
            extra_config: list[str] | None = None, timeout: float = 120.0,
            input: str | None = None) -> str:
        cmd = ["git", *self._git_config_args(), *(extra_config or []), *args]
        try:
            p = subprocess.run(cmd, cwd=workspace, env=self._git_env(extra_env), capture_output=True,
                               text=True, timeout=timeout, input=input)
        except subprocess.TimeoutExpired:
            raise GitProviderError(f"git {args[0]} timed out after {timeout:.0f} s") from None
        if p.returncode != 0:
            raise GitProviderError(self._scrub(f"git {args[0]} failed ({p.returncode}): "
                                               f"{(p.stderr or p.stdout).strip()[-800:]}"))
        return self._scrub(p.stdout)

    # -- workspace ----------------------------------------------------------------------------
    def init_workspace(self, workspace: Path, repo: RepoRef) -> None:
        """git init (branch main), identity in the repo's own config, origin without credentials."""
        workspace.mkdir(parents=True, exist_ok=True)
        if not (workspace / ".git").exists():
            self.git(workspace, "init", "-q", "-b", "main")
        self.git(workspace, "config", "user.name", self.identity.name)
        self.git(workspace, "config", "user.email", self.identity.email)
        remotes = self.git(workspace, "remote").split()
        if repo.remote_url:
            if "origin" in remotes:
                self.git(workspace, "remote", "set-url", "origin", repo.remote_url)
            else:
                self.git(workspace, "remote", "add", "origin", repo.remote_url)

    def head(self, workspace: Path) -> str:
        return self.git(workspace, "rev-parse", "HEAD").strip()

    def commit(self, workspace: Path, *, issue: int | None, run_id: str, stage: str,
               ledger_id: str, body: str = "", paths: list[str] | None = None) -> tuple[str, bool]:
        """Stage (all, or `paths`) and commit. Returns (sha, committed); nothing to commit ->
        (current HEAD, False)."""
        self.git(workspace, "add", "-A", "--", *(paths or ["."]))
        staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=workspace,
                                env=self._git_env()).returncode
        if staged == 0:
            return self.head(workspace), False
        msg = commit_message(issue, run_id, stage, ledger_id, body)
        self.git(workspace, "commit", "-q", "-F", "-", input=msg, timeout=60)
        sha = self.head(workspace)
        events.log("git_commit", workspace=str(workspace), sha=sha, issue=issue, run_id=run_id,
                   stage=stage, ledger_id=ledger_id)
        return sha, True

    def tag(self, workspace: Path, name: str, message: str = "") -> str:
        """Annotated tag at HEAD (idempotent when it already points at HEAD)."""
        if not _TAG_RE.fullmatch(name):
            raise GitProviderError(f"bad tag name {name!r}")
        head = self.head(workspace)
        existing = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{name}^{{}}"],
                                  cwd=workspace, env=self._git_env(), capture_output=True, text=True)
        if existing.returncode == 0:
            if existing.stdout.strip() != head:
                raise GitProviderError(f"tag {name} already exists at another commit")
            return head
        self.git(workspace, "tag", "-a", name, "-m", message or name)
        events.log("git_tag", workspace=str(workspace), tag=name, sha=head)
        return head

    # -- provider-specific --------------------------------------------------------------------
    def push(self, workspace: Path, refs: list[str]) -> None:  # pragma: no cover - abstract
        raise NotImplementedError


class GitHubProvider(_GitBase):
    """Product repos on the bot's GitHub account."""

    kind = "github"

    def __init__(self, token: str, owner: str, identity: Identity,
                 api_url: str = "https://api.github.com", web_host: str = "github.com",
                 transport: httpx.BaseTransport | None = None):
        if not token or not owner:
            raise GitProviderError("GitHubProvider needs BOT_GITHUB_TOKEN and BOT_GITHUB_OWNER")
        super().__init__(identity, secrets=(token,))
        self._token = token
        self.owner = owner
        self.web_host = web_host
        self._http = httpx.Client(
            base_url=api_url, transport=transport, timeout=30.0,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "delivery-factory"})
        self._issue_cache: dict[tuple[str, str], IssueRef] = {}

    # -- REST ---------------------------------------------------------------------------------
    def _req(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise GitProviderError(self._scrub(f"GitHub {method} {path}: {type(e).__name__}"))
        return r

    def _fail(self, r: httpx.Response, what: str) -> GitProviderError:
        try:
            msg = r.json().get("message", "")
        except Exception:
            msg = r.text[:200]
        return GitProviderError(self._scrub(f"{what}: HTTP {r.status_code} {msg}"))

    def _repo_ref(self, data: dict, created: bool) -> RepoRef:
        return RepoRef(owner=data["owner"]["login"], name=data["name"], html_url=data["html_url"],
                       remote_url=data["clone_url"], created=created)

    def ensure_repo(self, name: str, description: str = "") -> RepoRef:
        """GET first; create with POST /user/repos (public) only when it does not exist."""
        if not _NAME_RE.fullmatch(name):
            raise GitProviderError(f"bad repo name {name!r}")
        r = self._req("GET", f"/repos/{self.owner}/{name}")
        if r.status_code == 200:
            return self._repo_ref(r.json(), created=False)
        if r.status_code != 404:
            raise self._fail(r, f"GET repo {name}")
        r = self._req("POST", "/user/repos", json={
            "name": name, "description": description[:350], "private": False,
            "has_issues": True, "has_wiki": False, "has_projects": False, "auto_init": False})
        if r.status_code == 201:
            ref = self._repo_ref(r.json(), created=True)
            events.log("git_repo_created", provider=self.kind, repo=ref.html_url)
            return ref
        if r.status_code == 422:  # created concurrently: read it back
            r2 = self._req("GET", f"/repos/{self.owner}/{name}")
            if r2.status_code == 200:
                return self._repo_ref(r2.json(), created=False)
        raise self._fail(r, f"create repo {name}")

    def find_issue(self, repo: RepoRef, plan_item: str) -> IssueRef | None:
        key = (repo.name, plan_item)
        if key in self._issue_cache:
            return self._issue_cache[key]
        mark = marker(plan_item)
        page = 1
        while True:
            r = self._req("GET", f"/repos/{repo.owner}/{repo.name}/issues",
                          params={"state": "all", "per_page": 100, "page": page})
            if r.status_code != 200:
                raise self._fail(r, "list issues")
            items = r.json()
            for it in items:
                if "pull_request" in it:
                    continue
                for found in _MARKER_RE.findall(it.get("body") or ""):
                    ref = IssueRef(number=it["number"], url=it["html_url"], plan_item=found)
                    self._issue_cache.setdefault((repo.name, found), ref)
                if mark in (it.get("body") or ""):
                    return self._issue_cache[key]
            if len(items) < 100:
                return None
            page += 1

    def ensure_issue(self, repo: RepoRef, plan_item: str, title: str, body: str,
                     labels: list[str] | None = None) -> IssueRef:
        """One issue per plan item: the hidden marker in the body makes it idempotent."""
        found = self.find_issue(repo, plan_item)
        if found:
            return found
        full_body = f"{body.rstrip()}\n\n{marker(plan_item)}\n"
        payload: dict[str, Any] = {"title": title[:250], "body": full_body}
        if labels:
            payload["labels"] = labels
        r = self._req("POST", f"/repos/{repo.owner}/{repo.name}/issues", json=payload)
        if r.status_code != 201:
            raise self._fail(r, "create issue")
        d = r.json()
        ref = IssueRef(number=d["number"], url=d["html_url"], plan_item=plan_item, created=True)
        self._issue_cache[(repo.name, plan_item)] = ref
        events.log("git_issue_created", provider=self.kind, repo=repo.html_url, issue=ref.number,
                   plan_item=plan_item)
        return ref

    def comment_issue(self, repo: RepoRef, number: int, body: str) -> None:
        r = self._req("POST", f"/repos/{repo.owner}/{repo.name}/issues/{int(number)}/comments",
                      json={"body": body})
        if r.status_code != 201:
            raise self._fail(r, "comment issue")

    def close_issue(self, repo: RepoRef, number: int) -> None:
        r = self._req("PATCH", f"/repos/{repo.owner}/{repo.name}/issues/{int(number)}",
                      json={"state": "closed"})
        if r.status_code != 200:
            raise self._fail(r, "close issue")

    # -- push ---------------------------------------------------------------------------------
    def push(self, workspace: Path, refs: list[str]) -> None:
        """git push origin <refs> over https; credentials only via GIT_ASKPASS for this child."""
        remote = self.git(workspace, "remote", "get-url", "origin").strip()
        if "@" in remote.split("//", 1)[-1].split("/", 1)[0]:
            raise GitProviderError("origin URL carries credentials; refusing to push")
        tmp = Path(tempfile.mkdtemp(prefix="factory-askpass-"))
        try:
            script = tmp / "askpass.sh"
            script.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                f'  Username*) printf \'%s\\n\' "${_ASKPASS_USER_VAR}" ;;\n'
                f'  *) printf \'%s\\n\' "${_ASKPASS_TOKEN_VAR}" ;;\n'
                "esac\n")
            script.chmod(stat.S_IRWXU)
            self.git(workspace, "push", "-q", "origin", *refs,
                     extra_env={"GIT_ASKPASS": str(script), _ASKPASS_USER_VAR: self.owner,
                                _ASKPASS_TOKEN_VAR: self._token},
                     # never let a credential helper store or supply the token
                     extra_config=["-c", "credential.helper="],
                     timeout=180)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        events.log("git_push", provider=self.kind, workspace=str(workspace), refs=refs)


class PlainGitProvider(_GitBase):
    """Sandbox provider: a plain git remote (SIMHOURS_GIT_REMOTE), issues in plan/issues.json.

    The remote may contain '{name}' (one repo per product) or be a single URL / path. Pushing
    uses whatever credentials the sandbox set up for that remote; this class adds none.
    remote=None keeps everything local (no push)."""

    kind = "plain"
    ISSUES_FILE = "plan/issues.json"

    def __init__(self, remote: str | None, identity: Identity):
        super().__init__(identity)
        self.remote = remote or None

    def ensure_repo(self, name: str, description: str = "") -> RepoRef:
        if not _NAME_RE.fullmatch(name):
            raise GitProviderError(f"bad repo name {name!r}")
        url = (self.remote.replace("{name}", name) if self.remote else "")
        return RepoRef(owner="", name=name, html_url=url, remote_url=url, created=False)

    def _issues_path(self, workspace: Path) -> Path:
        return workspace / self.ISSUES_FILE

    def _load(self, workspace: Path) -> list[dict]:
        p = self._issues_path(workspace)
        return json.loads(p.read_text()) if p.exists() else []

    def find_issue(self, repo: RepoRef, plan_item: str, workspace: Path) -> IssueRef | None:
        for it in self._load(workspace):
            if marker(plan_item) in it["body"]:
                return IssueRef(number=it["number"], url=f"{self.ISSUES_FILE}#{it['number']}",
                                plan_item=plan_item)
        return None

    def ensure_issue(self, repo: RepoRef, plan_item: str, title: str, body: str,
                     labels: list[str] | None = None, *, workspace: Path) -> IssueRef:
        found = self.find_issue(repo, plan_item, workspace)
        if found:
            return found
        items = self._load(workspace)
        number = max((it["number"] for it in items), default=0) + 1
        items.append({"number": number, "title": title, "state": "open", "labels": labels or [],
                      "body": f"{body.rstrip()}\n\n{marker(plan_item)}\n"})
        p = self._issues_path(workspace)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(items, indent=2) + "\n")
        events.log("git_issue_created", provider=self.kind, repo=repo.name, issue=number,
                   plan_item=plan_item)
        return IssueRef(number=number, url=f"{self.ISSUES_FILE}#{number}", plan_item=plan_item,
                        created=True)

    def push(self, workspace: Path, refs: list[str]) -> None:
        if not self.remote:
            return
        self.git(workspace, "push", "-q", "origin", *refs, timeout=180)
        events.log("git_push", provider=self.kind, workspace=str(workspace), refs=refs)


def _setting(name: str) -> str:
    from dotenv import dotenv_values

    from harness import config
    file_vals = dotenv_values(config.DOTENV_PATH) if config.DOTENV_PATH.exists() else {}
    return (os.environ.get(name) or file_vals.get(name) or "").strip()


def make_provider() -> GitHubProvider | PlainGitProvider:
    """SIMHOURS_GIT_REMOTE (sandbox) wins; else the GitHub bot; else local-only plain git."""
    identity = Identity(_setting("BOT_GIT_NAME") or "delivery-factory",
                        _setting("BOT_GIT_EMAIL") or "delivery-factory@localhost")
    remote = _setting("SIMHOURS_GIT_REMOTE")
    if remote:
        return PlainGitProvider(remote, identity)
    token, owner = _setting("BOT_GITHUB_TOKEN"), _setting("BOT_GITHUB_OWNER")
    if token and owner:
        return GitHubProvider(token, owner, identity)
    return PlainGitProvider(None, identity)
