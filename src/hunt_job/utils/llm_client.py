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
    reasoning_tokens: int = 0
    stage: str = ""
    note: str = ""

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


def _extract_usage(
    response, model: str, stage: str = "", requested_max_tokens: int = 0,
) -> LLMUsage:
    usage = getattr(response, "usage", None)
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    cached = 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = int(getattr(details, "cached_tokens", 0) or 0)

    # Diagnostic: figure out WHY completion_tokens might exceed requested
    # max_tokens (proxy-side reasoning/thinking tokens? finish_reason mismatch?
    # a completion_tokens_details field OpenAI-style providers expose?).
    reasoning = 0
    comp_details = getattr(usage, "completion_tokens_details", None)
    if comp_details is not None:
        reasoning = int(getattr(comp_details, "reasoning_tokens", 0) or 0)

    note = ""
    if requested_max_tokens and completion > requested_max_tokens:
        finish_reason = ""
        msg = None
        try:
            finish_reason = getattr(response.choices[0], "finish_reason", "") or ""
            msg = response.choices[0].message
        except Exception:
            pass
        extra_fields = []
        if msg is not None:
            for attr in ("reasoning_content", "thinking", "thinking_blocks"):
                val = getattr(msg, attr, None)
                if val:
                    extra_fields.append(f"{attr}={len(str(val))}chars")
        usage_dump = None
        for method in ("model_dump", "dict"):
            fn = getattr(usage, method, None)
            if callable(fn):
                try:
                    usage_dump = fn()
                except Exception:
                    pass
                break
        note = (
            f"completion={completion} > max_tokens={requested_max_tokens}; "
            f"finish_reason={finish_reason!r}; reasoning_tokens={reasoning}; "
            f"message_extra_fields={extra_fields or 'none'}; "
            f"raw_usage={usage_dump if usage_dump is not None else vars(usage) if usage else None}"
        )

    return LLMUsage(
        model=model,
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_prompt_tokens=cached,
        reasoning_tokens=reasoning,
        stage=stage,
        note=note,
    )


def chat(
    prompt: str,
    *,
    model: str = MODEL_CHEAP,
    max_tokens: int = 1500,
    temperature: float = 0.2,
    timeout: int = 90,
    stage: str = "",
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
        "api_key": os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"),
        "timeout": timeout,
        "num_retries": _NUM_RETRIES,
        # Diagnostics showed completion_tokens regularly blowing past max_tokens
        # via server-side "reasoning_tokens" (5-6.7k/call) on a plain
        # extraction/scoring task that never asked for it. Explicitly disable —
        # if the proxy rejects the param outright, fall back without it below.
        "thinking": {"type": "disabled"},
    }
    if _BASE_URL:
        kwargs["api_base"] = _BASE_URL
        # gwai blocks the default "Anthropic/Python ..." User-Agent with 403
        kwargs["extra_headers"] = {"user-agent": "hunt-job/1.0"}

    try:
        response = litellm.completion(**kwargs)
    except Exception as exc:
        if "thinking" in str(exc).lower():
            kwargs.pop("thinking", None)
            try:
                response = litellm.completion(**kwargs)
            except Exception as exc2:
                from hunt_job.utils.api_errors import wrap_llm_error

                raise wrap_llm_error(exc2) from exc2
        else:
            from hunt_job.utils.api_errors import wrap_llm_error

            raise wrap_llm_error(exc) from exc
    text = response.choices[0].message.content or ""
    usage = _extract_usage(response, model, stage=stage, requested_max_tokens=max_tokens)
    if usage.note:
        print(f"[llm_client] DIAGNOSTIC stage={stage or 'unknown'} model={model} {usage.note}")
    return text, usage


def chat_model(
    prompt: str,
    schema,
    *,
    model: str = MODEL_CHEAP,
    max_tokens: int = 1500,
    temperature: float = 0.2,
    timeout: int = 90,
    stage: str = "",
):
    """Completion parsed into a Pydantic model, with one repair retry on bad JSON.

    Returns (instance, list[LLMUsage]). Raises after the retry also fails.
    """
    from hunt_job.utils.json_parse import parse_model_from_llm

    usages: list[LLMUsage] = []
    text, usage = chat(
        prompt, model=model, max_tokens=max_tokens,
        temperature=temperature, timeout=timeout, stage=stage,
    )
    usages.append(usage)
    try:
        return parse_model_from_llm(text, schema), usages
    except Exception as exc:
        print(f"[llm_client] stage={stage or 'unknown'} JSON parse failed, retrying once: {exc}")
        repair = (
            f"{prompt}\n\nYour previous answer could not be parsed "
            f"({exc}). Return ONLY the valid JSON object — no other text."
        )
        text, usage = chat(
            repair, model=model, max_tokens=max_tokens,
            temperature=0.0, timeout=timeout, stage=stage,
        )
        usages.append(usage)
        return parse_model_from_llm(text, schema), usages
