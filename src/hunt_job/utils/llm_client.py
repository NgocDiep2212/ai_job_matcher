"""Throttled LiteLLM helper shared by all direct (non-agent) LLM calls.

Centralizes:
  - proxy support (ANTHROPIC_BASE_URL + neutral User-Agent, gwai blocks the SDK UA)
  - minimum spacing between calls behind the proxy (Cloudflare 429 protection)
  - retry configuration
  - per-call token usage reporting so the pipeline can compute exact costs
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

_BASE_URL = os.getenv("ANTHROPIC_BASE_URL") or None
_USING_PROXY = bool(_BASE_URL)
_MIN_INTERVAL = (
    float(os.getenv("PROXY_MIN_REQUEST_INTERVAL", "12")) if _USING_PROXY else 0.0
)
_NUM_RETRIES = int(os.getenv("ANTHROPIC_MAX_RETRIES", "1" if _USING_PROXY else "2"))

MODEL_SMART = os.getenv("MODEL", "anthropic/claude-sonnet-4-6")
MODEL_CHEAP = os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5")

_throttle_lock = threading.Lock()
_last_call = 0.0


@dataclass
class LLMUsage:
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_prompt_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


def _wait_for_slot() -> None:
    global _last_call
    if _MIN_INTERVAL <= 0:
        return
    with _throttle_lock:
        now = time.monotonic()
        wait = _MIN_INTERVAL - (now - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()


def _extract_usage(response, model: str) -> LLMUsage:
    usage = getattr(response, "usage", None)
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    cached = 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = int(getattr(details, "cached_tokens", 0) or 0)
    return LLMUsage(
        model=model,
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_prompt_tokens=cached,
    )


def chat(
    prompt: str,
    *,
    model: str = MODEL_CHEAP,
    max_tokens: int = 1500,
    temperature: float = 0.2,
    timeout: int = 90,
) -> tuple[str, LLMUsage]:
    """Single-turn completion. Returns (text, usage). Raises on failure after retries."""
    _wait_for_slot()

    import litellm

    litellm.suppress_debug_info = True

    kwargs: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "api_key": os.getenv("ANTHROPIC_API_KEY"),
        "timeout": timeout,
        "num_retries": _NUM_RETRIES,
    }
    if _BASE_URL:
        kwargs["api_base"] = _BASE_URL
        # gwai blocks the default "Anthropic/Python ..." User-Agent with 403
        kwargs["extra_headers"] = {"user-agent": "hunt-job/1.0"}

    try:
        response = litellm.completion(**kwargs)
    except Exception as exc:
        from hunt_job.utils.api_errors import wrap_llm_error

        raise wrap_llm_error(exc) from exc
    text = response.choices[0].message.content or ""
    return text, _extract_usage(response, model)


def chat_model(
    prompt: str,
    schema,
    *,
    model: str = MODEL_CHEAP,
    max_tokens: int = 1500,
    temperature: float = 0.2,
    timeout: int = 90,
):
    """Completion parsed into a Pydantic model, with one repair retry on bad JSON.

    Returns (instance, list[LLMUsage]). Raises after the retry also fails.
    """
    from hunt_job.utils.json_parse import parse_model_from_llm

    usages: list[LLMUsage] = []
    text, usage = chat(
        prompt, model=model, max_tokens=max_tokens,
        temperature=temperature, timeout=timeout,
    )
    usages.append(usage)
    try:
        return parse_model_from_llm(text, schema), usages
    except Exception as exc:
        repair = (
            f"{prompt}\n\nYour previous answer could not be parsed "
            f"({exc}). Return ONLY the valid JSON object — no other text."
        )
        text, usage = chat(
            repair, model=model, max_tokens=max_tokens,
            temperature=0.0, timeout=timeout,
        )
        usages.append(usage)
        return parse_model_from_llm(text, schema), usages
