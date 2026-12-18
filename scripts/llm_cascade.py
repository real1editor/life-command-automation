#!/usr/bin/env python3
"""Centralized free-tier LLM cascade (stdlib only).

Tries models in order. On 429/503/404/timeout/invalid response, marks the
(provider, model) unavailable for this run and immediately tries the next.
No long SDK retries/sleeps.

Providers:
- google: Google AI Studio Generative Language API (GEMINI_API_KEY)
- openrouter: OpenRouter chat completions (OPENROUTER_API_KEY)

Usage:
  from llm_cascade import generate_text
  text = generate_text("prompt...")

CLI:
  python scripts/llm_cascade.py --prompt "Say OK"
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Iterable

GOOGLE_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

# Ordered cascade. Direct Google first (per-model quotas), then OpenRouter.
# Google AI Studio enforces separate free-tier quotas per model.
DEFAULT_MODEL_CASCADE: list[tuple[str, str]] = [
    ("google", "gemini-2.5-flash-lite"),
    ("google", "gemini-2.5-flash"),
    ("google", "gemini-3.1-flash-lite"),
    ("google", "gemini-3.5-flash-lite"),
    ("google", "gemini-3.8-flash"),
    ("google", "gemma-4-31b-it"),
    ("google", "gemma-4-26b-a4b-it"),
    ("openrouter", "@preset/free-cascade"),
    ("openrouter", "openrouter/free"),
    ("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free"),
    ("openrouter", "google/gemma-4-31b-it:free"),
]


@dataclass
class CascadeResult:
    text: str
    provider: str
    model: str
    attempts: int


class CascadeExhausted(RuntimeError):
    pass


def _log(msg: str) -> None:
    print(f"[llm_cascade] {msg}", file=sys.stderr, flush=True)


def _env_key(provider: str) -> str | None:
    if provider == "google":
        return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or os.getenv("GOOGLE_GENERATIVE_AI_API_KEY")
    if provider == "openrouter":
        return os.getenv("OPENROUTER_API_KEY")
    return None


def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: int) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _should_skip(provider: str, model: str) -> str | None:
    key = _env_key(provider)
    if not key:
        return f"missing API key for {provider}"
    return None


def _call_google(model: str, prompt: str, timeout: int) -> str:
    key = _env_key("google")
    assert key
    url = GOOGLE_ENDPOINT.format(model=model) + f"?key={key}"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1024},
    }
    data = _post_json(url, payload, {"Content-Type": "application/json"}, timeout)
    candidates = data.get("candidates") or []
    for c in candidates:
        parts = ((c.get("content") or {}).get("parts") or [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if text:
            return text
    raise RuntimeError(f"empty response: {json.dumps(data)[:300]}")


def _call_openrouter(model: str, prompt: str, timeout: int) -> str:
    key = _env_key("openrouter")
    assert key
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 1024,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "HTTP-Referer": os.getenv("OPENROUTER_SITE_URL", "https://github.com/real1editor/life-command-automation"),
        "X-Title": os.getenv("OPENROUTER_APP_NAME", "life-command-automation"),
    }
    data = _post_json(OPENROUTER_ENDPOINT, payload, headers, timeout)
    choices = data.get("choices") or []
    for ch in choices:
        msg = ch.get("message") or {}
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(p.get("text", "") for p in content if isinstance(p, dict)).strip()
            if text:
                return text
    if data.get("error"):
        raise RuntimeError(json.dumps(data["error"])[:400])
    raise RuntimeError(f"empty response: {json.dumps(data)[:300]}")


def _call(provider: str, model: str, prompt: str, timeout: int) -> str:
    if provider == "google":
        return _call_google(model, prompt, timeout)
    if provider == "openrouter":
        return _call_openrouter(model, prompt, timeout)
    raise ValueError(f"unknown provider: {provider}")


def generate_text(
    prompt: str,
    *,
    cascade: Iterable[tuple[str, str]] | None = None,
    timeout: int = 25,
    unavailable: set[tuple[str, str]] | None = None,
) -> CascadeResult:
    models = list(cascade or DEFAULT_MODEL_CASCADE)
    unavailable = set() if unavailable is None else unavailable
    attempts = 0
    errors: list[str] = []

    for provider, model in models:
        key = (provider, model)
        if key in unavailable:
            continue
        skip = _should_skip(provider, model)
        if skip:
            unavailable.add(key)
            errors.append(f"{provider}/{model}: {skip}")
            continue
        attempts += 1
        try:
            _log(f"trying {provider}/{model}")
            text = _call(provider, model, prompt, timeout)
            _log(f"ok {provider}/{model}")
            return CascadeResult(text=text, provider=provider, model=model, attempts=attempts)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            msg = f"HTTP {e.code} {body}".strip()
            errors.append(f"{provider}/{model}: {msg}")
            if e.code in (429, 503, 404, 400, 401, 403):
                unavailable.add(key)
            _log(f"fail {provider}/{model}: {msg}")
            continue
        except Exception as e:
            msg = str(e)[:300]
            errors.append(f"{provider}/{model}: {msg}")
            unavailable.add(key)
            _log(f"fail {provider}/{model}: {msg}")
            continue

    raise CascadeExhausted("All models unavailable. " + " | ".join(errors[-6:]))


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--prompt", required=True)
    p.add_argument("--timeout", type=int, default=25)
    args = p.parse_args(argv)
    try:
        r = generate_text(args.prompt, timeout=args.timeout)
        print(r.text)
        _log(f"used {r.provider}/{r.model} in {r.attempts} attempt(s)")
        return 0
    except CascadeExhausted as e:
        _log(str(e))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
