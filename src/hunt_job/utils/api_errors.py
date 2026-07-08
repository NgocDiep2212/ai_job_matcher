"""Map LiteLLM / proxy HTTP errors to actionable user messages."""
from __future__ import annotations


class QuotaExceededError(RuntimeError):
    """Non-retryable billing / cost-cap error from the LLM proxy."""


def is_quota_exceeded(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "cost_limit_exceeded",
            "billing_error",
            "usage limit reached",
            "insufficient_quota",
            "credit balance",
        )
    ) or ("402" in str(exc) and "payment" in text)


def is_transient_rate_limit(exc: BaseException) -> bool:
    """429 that might clear after a short wait (NOT a hard cost cap)."""
    if is_quota_exceeded(exc):
        return False
    text = str(exc)
    return "RateLimit" in type(exc).__name__ or "429" in text


def is_model_not_found(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "model_not_found" in text or "no available channel for model" in text


def format_api_error(exc: BaseException) -> str | None:
    text = str(exc)

    if is_model_not_found(exc):
        return (
            "**Model not available on proxy** (`model_not_found`). "
            "Run `uv run python test_proxy.py` to list available models, "
            "then set `MODEL` / `MODEL_CHEAP` in `.env` to match "
            "(many proxies lack Haiku — use `anthropic/claude-sonnet-4-6` for both tiers)."
        )

    if is_quota_exceeded(exc):
        # Try to surface gwai's limit/used numbers when present
        detail = ""
        if "cost_limit_exceeded" in text.lower():
            detail = " (gwai proxy total cost limit reached — often $10/account)"
        return (
            f"**Quota / credit exhausted on gwai proxy**{detail}. "
            "Top up credit on the gwai dashboard or wait for the billing cycle to reset, then retry. "
            "Do not retry immediately — this error will not clear after a few seconds."
        )

    if is_transient_rate_limit(exc):
        return (
            "gwai proxy rate-limit (429). Wait **30–60 seconds**, "
            "and increase `PROXY_MIN_REQUEST_INTERVAL` in `.env` if needed."
        )

    return None


def wrap_llm_error(exc: BaseException) -> BaseException:
    """Re-raise quota errors as QuotaExceededError with a clear message."""
    if is_quota_exceeded(exc):
        msg = format_api_error(exc) or str(exc)
        return QuotaExceededError(msg.replace("**", ""))
    return exc
