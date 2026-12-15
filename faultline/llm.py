"""One chat model behind an OpenAI-compatible endpoint, with every reply cached on disk and every call measured.

Set FAULTLINE_LLM_BASE_URL, FAULTLINE_LLM_API_KEY and FAULTLINE_LLM_MODEL (defaults: Groq, GROQ_API_KEY,
openai/gpt-oss-120b). Prices for the cost column come from PRICES below, or from FAULTLINE_PRICE_IN and
FAULTLINE_PRICE_OUT, in USD per million tokens. A cached reply costs nothing to replay, so `make eval` can rerun every number without a key.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request

CACHE_DIR = os.path.join("results", "llm_cache")
# USD per million tokens (input, output), as listed on console.groq.com/docs/models on 2026-12-14.
NO_TOOLS = "\n\nReply with the JSON only. Do not call a tool."
PRICES = {"openai/gpt-oss-120b": (0.33, 0.71), "openai/gpt-oss-20b": (0.17, 0.36), "qwen/qwen3.8-27b": (0.80, 4.00)}


def settings(model: str | None = None) -> dict:
    model = model or os.environ.get("FAULTLINE_LLM_MODEL", "openai/gpt-oss-120b")
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return {
        "base_url": os.environ.get("FAULTLINE_LLM_BASE_URL", "https://api.groq.com/openai/v1"),
        "api_key": os.environ.get("FAULTLINE_LLM_API_KEY") or os.environ.get("GROQ_API_KEY", ""),
        "model": model,
        "price_in": float(os.environ.get("FAULTLINE_PRICE_IN", price_in)),
        "price_out": float(os.environ.get("FAULTLINE_PRICE_OUT", price_out)),
    }


class QuotaExhausted(RuntimeError):
    """The provider will not answer for a while; `wait` is how many seconds it said."""

    def __init__(self, message: str, wait: float = 0.0) -> None:
        super().__init__(message)
        self.wait = wait


def chat(system: str, user: str, *, model: str | None = None, max_tokens: int = 3000, cache_only: bool = False) -> dict:
    """Ask the model once. Returns text, token counts, seconds, cost and whether the reply came from the cache."""
    cfg = settings(model)
    key = hashlib.sha256(json.dumps([cfg["model"], system, user, max_tokens, "v2"]).encode()).hexdigest()[:32]
    path = os.path.join(CACHE_DIR, cfg["model"].replace("/", "__"), key + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f) | {"cached": True}
    if cache_only:
        raise QuotaExhausted("no cached reply and cache_only is set")
    payload = {
        "model": cfg["model"], "temperature": 0, "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if cfg["model"].startswith("openai/gpt-oss"):  # reasoning models: keep the thinking short so the reply fits
        payload["reasoning_effort"] = "low"
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions", data=body,
        headers={"Authorization": "Bearer " + cfg["api_key"], "Content-Type": "application/json", "User-Agent": "python-client"},
    )
    waited = 0.0
    for attempt in range(8):
        started = time.time()
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = json.load(response)
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            retry = exc.headers.get("retry-after")
            if exc.code == 429 and retry and float(retry) > 120:
                raise QuotaExhausted(f"rate limit resets in {retry}s: {detail}", float(retry)) from None
            if exc.code in (429, 500, 502, 503, 529) and attempt < 7:
                pause = min(60.0, float(retry) + 1 if retry else 5.0 * (attempt + 1))
                time.sleep(pause)
                waited += pause
                continue
            if exc.code == 400 and "called a tool" in detail and not payload["messages"][-1]["content"].endswith(NO_TOOLS):
                payload["messages"][-1]["content"] += NO_TOOLS  # the same rule for every system
                request.data = json.dumps(payload).encode()
                continue
            raise RuntimeError(f"LLM call failed with HTTP {exc.code}: {detail}") from None
        except (OSError, TimeoutError, json.JSONDecodeError) as exc:  # dropped connections, half-read replies
            if attempt == 7:
                raise RuntimeError(f"LLM call failed: {exc}") from None
            time.sleep(5.0)
    seconds = time.time() - started
    usage = data.get("usage", {})
    tokens_in, tokens_out = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    out = {
        "text": data["choices"][0]["message"].get("content") or "", "model": cfg["model"],
        "tokens_in": tokens_in, "tokens_out": tokens_out, "seconds": seconds,
        "cost": (tokens_in * cfg["price_in"] + tokens_out * cfg["price_out"]) / 1e6,
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    return out | {"cached": False, "waited": waited}
