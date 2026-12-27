"""Vertex AI Claude client for Rota, modelled on
/workspace/antigravity-jobs/tools/voltgrid-r53/lib/vertex_claude.py.

- Endpoint: Vertex AI publishers/anthropic rawPredict (location "global").
- Prompt caching is mandatory: the static system prompt carries cache_control {"type": "ephemeral"}.
- Clean context: compact() collapses long histories into one summary turn.
- Fallback: when Vertex AI Claude is unavailable (quota 0 -> HTTP 429, data sharing off -> 403,
  model missing -> 404), the same prompt is sent to the Antigravity CLI (`agy --print`).

Env:
  GOOGLE_CLOUD_PROJECT=voltgridnews
  VERTEX_LOCATION=global
  VERTEX_CLAUDE_MODELS=claude-sonnet-5-6,claude-opus-5-6   (tried in order)
  GCLOUD_BIN=/workspace/voltgrid-dual-gpu/google-cloud-sdk/bin/gcloud
  AGY_BIN=/home/box/.local/bin/agy
  AGY_MODEL=gemini-4-neon-medium      (agy Claude pool may be exhausted; Gemini pool is the safe fallback)
  LLM_FALLBACK_AGY=1
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any, Callable

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "voltgridnews")
LOCATION = os.environ.get("VERTEX_LOCATION", "global")
GCLOUD = os.environ.get("GCLOUD_BIN", "gcloud")
AGY = os.environ.get("AGY_BIN", "agy")
CACHE = {"type": "ephemeral"}  # mandatory prompt caching marker
MAX_TOKENS = int(os.environ.get("VERTEX_MAX_TOKENS", "8192"))
COMPACT_AT = 400_000  # characters of conversation before compaction
DEFAULT_MODELS = ["claude-sonnet-5-6", "claude-opus-5-6"]


class Unavailable(Exception):
    """Raised when no configured backend can answer."""


def models() -> list[str]:
    raw = os.environ.get("VERTEX_CLAUDE_MODELS", "")
    return [m.strip() for m in raw.split(",") if m.strip()] or list(DEFAULT_MODELS)


def url(model: str) -> str:
    return (
        f"https://aiplatform.googleapis.com/v1/projects/{PROJECT}/locations/{LOCATION}"
        f"/publishers/anthropic/models/{model}:rawPredict"
    )


def _token() -> str:
    gcloud = GCLOUD if os.path.exists(GCLOUD) else (shutil.which("gcloud") or GCLOUD)
    try:
        return subprocess.check_output([gcloud, "auth", "print-access-token"], stderr=subprocess.DEVNULL, timeout=60).decode().strip()
    except Exception:
        pass
    # On Cloud Run use the metadata server (service account) instead of gcloud.
    try:
        req = urllib.request.Request(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())["access_token"]
    except Exception as exc:  # noqa: BLE001
        raise Unavailable(f"no Google access token ({type(exc).__name__})") from exc


def build_request(system: str, messages: list[dict[str, Any]], max_tokens: int = MAX_TOKENS) -> dict[str, Any]:
    """Static system prompt is cached; dynamic turns stay in messages."""
    return {
        "anthropic_version": "vertex-2023-10-16",
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": CACHE}],
        "messages": messages,
    }


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


def compact(messages: list[dict[str, Any]], summarize: Callable[[list[dict[str, Any]]], str] | None = None,
            threshold: int = COMPACT_AT) -> list[dict[str, Any]]:
    """Clean-context helper: collapse a multi-turn history into one summary turn, keeping the latest turn."""
    size = sum(len(json.dumps(m)) for m in messages)
    if len(messages) <= 1 or size < threshold:
        return messages
    summarize = summarize or (lambda ms: json.dumps(ms, ensure_ascii=False)[:20000])
    last = messages[-1]
    tail = last["content"] if isinstance(last["content"], list) else [{"type": "text", "text": last["content"]}]
    return [{"role": "user", "content": [{"type": "text", "text": "Compacted prior context:\n" + summarize(messages[:-1])}] + list(tail)}]


def _vertex(model: str, body: dict[str, Any], tok: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url(model),
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json", "x-goog-user-project": PROJECT},
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        msg = exc.read().decode(errors="replace").replace(tok, "[redacted]")[:300]
        if exc.code in (403, 404, 429):
            raise Unavailable(f"{model} HTTP {exc.code} {msg}") from exc
        raise Unavailable(f"{model} HTTP {exc.code} {msg}") from exc
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    return {"backend": "vertex", "model": data.get("model", model), "text": text, "usage": data.get("usage", {})}


def _agy(system: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    agy = AGY if os.path.exists(AGY) else shutil.which(AGY)
    if not agy:
        raise Unavailable("agy CLI not found")
    prompt = system + "\n\n" + "\n\n".join(f"[{m['role']}]\n{_text_of(m['content'])}" for m in messages)
    cmd = [agy, "--print", prompt, "--output-format", "text"]
    if os.environ.get("AGY_MODEL"):
        cmd += ["--model", os.environ["AGY_MODEL"]]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=900, check=False)
    except Exception as exc:  # noqa: BLE001
        raise Unavailable(f"agy failed ({type(exc).__name__})") from exc
    if out.returncode != 0:
        raise Unavailable(f"agy exit {out.returncode}: {out.stderr.strip()[-300:]}")
    return {"backend": "agy", "model": os.environ.get("AGY_MODEL", "default"), "text": out.stdout.strip(), "usage": {}}


def complete(system: str, messages: list[dict[str, Any]], max_tokens: int = MAX_TOKENS) -> dict[str, Any]:
    """Try Vertex AI Claude models in order, then fall back to agy. Returns {backend, model, text, usage, errors}."""
    messages = compact(messages)
    errors: list[str] = []
    try:
        tok = _token()
        body = build_request(system, messages, max_tokens)
        for model in models():
            try:
                res = _vertex(model, body, tok)
                res["errors"] = errors
                return res
            except Unavailable as exc:
                errors.append(str(exc))
    except Unavailable as exc:
        errors.append(str(exc))
    if os.environ.get("LLM_FALLBACK_AGY", "1") == "1":
        try:
            res = _agy(system, messages)
            res["errors"] = errors
            return res
        except Unavailable as exc:
            errors.append(str(exc))
    raise Unavailable(" | ".join(errors))
