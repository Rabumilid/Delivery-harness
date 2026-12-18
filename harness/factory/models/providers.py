"""Model providers behind one interface: OpenAI-compatible, Anthropic, scripted (recorded replies).

complete() returns a Reply or raises ProviderError with kind:
  rate_limit (429; retry_after if given) | transient (5xx, timeout, connection) | fatal (other 4xx,
  bad response shape). API keys go only into request headers and never into errors or logs.
"""
from __future__ import annotations

import asyncio

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

import httpx

from harness.factory.models.registry import ModelSpec


@dataclass
class Reply:
    text: str
    tokens_in: int
    tokens_out: int
    model_reported: str = ""
    cost_usd: float | None = None    # actual cost reported by the gateway (OpenRouter usage accounting)


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after


class Provider(Protocol):
    async def complete(self, spec: ModelSpec, messages: list[dict[str, str]], *, json_mode: bool,
                       timeout_s: float, max_tokens: int, stage: str,
                       reasoning_effort: str | None = None) -> Reply: ...


def _http_error(r: httpx.Response) -> ProviderError:
    try:
        body = r.json()
        msg = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) \
            else body.get("error") or body.get("message") or ""
    except Exception:
        msg = r.text[:200]
    msg = f"HTTP {r.status_code}: {str(msg)[:200]}"
    if r.status_code == 429:
        ra = r.headers.get("retry-after")
        try:
            retry_after = float(ra) if ra else None
        except ValueError:
            retry_after = None
        return ProviderError("rate_limit", msg, 429, retry_after)
    if r.status_code >= 500 or r.status_code == 408:
        return ProviderError("transient", msg, r.status_code)
    if r.status_code == 400 and "generate json" in msg.lower():
        # the provider's JSON mode rejected the model's own output (often cut off): try the next model
        return ProviderError("transient", msg, r.status_code)
    return ProviderError("fatal", msg, r.status_code)


async def _post(url: str, headers: dict, body: dict, timeout_s: float,
                transport: httpx.AsyncBaseTransport | None) -> dict:
    try:
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as c:
            # total deadline: httpx timeouts are per read, and keep-alive bytes would reset them
            r = await asyncio.wait_for(c.post(url, headers=headers, json=body), timeout=timeout_s)
    except (httpx.TimeoutException, asyncio.TimeoutError):
        raise ProviderError("transient", f"timeout after {timeout_s:.0f} s") from None
    except httpx.HTTPError as e:
        raise ProviderError("transient", f"connection error: {type(e).__name__}") from None
    if r.status_code != 200:
        raise _http_error(r)
    try:
        return r.json()
    except ValueError:
        raise ProviderError("fatal", "response is not JSON") from None


def openrouter_headers() -> dict[str, str]:
    """Optional OpenRouter app attribution headers (no secrets)."""
    from harness import config
    h = {"X-Title": "delivery-harness"}
    if config.REPO_URL and "<you>" not in config.REPO_URL:
        h["HTTP-Referer"] = config.REPO_URL
    return h


class OpenAICompatProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def complete(self, spec, messages, *, json_mode, timeout_s, max_tokens, stage,
                       reasoning_effort=None) -> Reply:
        body: dict[str, Any] = {"model": spec.model, "messages": messages, "max_tokens": max_tokens}
        if json_mode and spec.capabilities.get("json_mode", True):
            body["response_format"] = {"type": "json_object"}
        if reasoning_effort and spec.capabilities.get("reasoning_effort"):
            body["reasoning_effort"] = reasoning_effort
        headers = {"Authorization": f"Bearer {spec.api_key}"}
        if spec.provider == "openrouter":
            body["usage"] = {"include": True}       # response carries the actual cost
            # reasoning models otherwise spend the whole max_tokens thinking and return no answer:
            # thinking is OFF unless the stage asks for medium/high (then bounded and hidden)
            if reasoning_effort in ("medium", "high"):
                body["reasoning"] = {"effort": reasoning_effort, "exclude": True}
            elif spec.capabilities.get("reasoning_required"):   # the endpoint refuses thinking off
                body["reasoning"] = {"effort": "low", "exclude": True}
            else:
                body["reasoning"] = {"enabled": False}
            headers.update(openrouter_headers())
        data = await _post(spec.base_url.rstrip("/") + "/chat/completions", headers, body,
                           timeout_s, self.transport)
        try:
            text = data["choices"][0]["message"]["content"] or ""
            finish = data["choices"][0].get("finish_reason")
        except (KeyError, IndexError, TypeError):
            raise ProviderError("fatal", "no choices[0].message.content in response") from None
        if not text.strip() and finish == "length":
            raise ProviderError("truncated", f"empty answer: max_tokens {max_tokens} used up (reasoning?)")
        u = data.get("usage") or {}
        cost = u.get("cost")
        return Reply(text, int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0),
                     data.get("model", ""),
                     float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None)


class AnthropicProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def complete(self, spec, messages, *, json_mode, timeout_s, max_tokens, stage,
                       reasoning_effort=None) -> Reply:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if json_mode:
            system = (system + "\n\nReply with one JSON object and nothing else.").strip()
        body: dict[str, Any] = {"model": spec.model, "max_tokens": max_tokens,
                                "messages": [m for m in messages if m["role"] != "system"]}
        if system:
            body["system"] = system
        base = spec.base_url.rstrip("/")
        url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
        data = await _post(url, {"x-api-key": spec.api_key, "anthropic-version": "2023-06-01"},
                           body, timeout_s, self.transport)
        text = "".join(b.get("text", "") for b in data.get("content") or []
                       if isinstance(b, dict) and b.get("type") == "text")
        u = data.get("usage") or {}
        return Reply(text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                     data.get("model", ""))


class ScriptedProvider:
    """Recorded replies per stage, for running the pipeline without model access.

    script: {stage: [reply, ...] | callable(messages) -> reply}; a reply is a str (JSON text) or
    a dict/list (dumped to JSON). A list is consumed in order and its last item repeats. A
    directory loads <dir>/<stage>/*.json (sorted) the same way."""

    def __init__(self, script: dict[str, Any] | None = None, directory: Path | None = None):
        self.script: dict[str, Any] = dict(script or {})
        self._pos: dict[str, int] = {}
        if directory and directory.exists():
            for d in sorted(p for p in directory.iterdir() if p.is_dir()):
                self.script.setdefault(d.name, [f.read_text() for f in sorted(d.glob("*.json"))])
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    async def complete(self, spec, messages, *, json_mode, timeout_s, max_tokens, stage,
                       reasoning_effort=None) -> Reply:
        self.calls.append((stage, messages))
        entry = self.script.get(stage)
        if entry is None:
            raise ProviderError("fatal", f"no scripted reply for stage {stage!r}")
        if callable(entry):
            out = entry(messages)
        else:
            i = self._pos.get(stage, 0)
            out = entry[min(i, len(entry) - 1)]
            self._pos[stage] = i + 1
        if isinstance(out, ProviderError):
            raise out
        text = out if isinstance(out, str) else json.dumps(out)
        prompt_chars = sum(len(m["content"]) for m in messages)
        return Reply(text, prompt_chars // 4, len(text) // 4, spec.model)


def default_providers(transport: httpx.AsyncBaseTransport | None = None,
                      scripted: ScriptedProvider | None = None) -> dict[str, Callable | Any]:
    return {"openai": OpenAICompatProvider(transport), "anthropic": AnthropicProvider(transport),
            "scripted": scripted or ScriptedProvider()}
