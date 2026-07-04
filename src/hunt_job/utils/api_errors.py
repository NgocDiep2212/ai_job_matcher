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
            "**Model không có trên proxy** (`model_not_found`). "
            "Chạy `uv run python test_proxy.py` để xem danh sách model khả dụng, "
            "rồi sửa `MODEL` / `MODEL_CHEAP` trong `.env` cho khớp "
            "(ví dụ nhiều proxy VN không có Haiku — dùng `anthropic/claude-sonnet-4-6` cho cả hai tier)."
        )

    if is_quota_exceeded(exc):
        # Try to surface gwai's limit/used numbers when present
        detail = ""
        if "cost_limit_exceeded" in text.lower():
            detail = " (giới hạn chi phí tổng trên proxy gwai đã đạt — thường $10/tài khoản)"
        return (
            f"**Hết quota / credit trên proxy gwai**{detail}. "
            "Vào dashboard gwai để nạp thêm credit hoặc đợi reset chu kỳ, rồi chạy lại. "
            "Không retry — lỗi này không tự hết sau vài giây."
        )

    if is_transient_rate_limit(exc):
        return (
            "Proxy gwai rate-limit (429). Đợi **30–60 giây**, "
            "tăng `PROXY_MIN_REQUEST_INTERVAL` trong `.env` nếu cần."
        )

    return None


def wrap_llm_error(exc: BaseException) -> BaseException:
    """Re-raise quota errors as QuotaExceededError with a clear message."""
    if is_quota_exceeded(exc):
        msg = format_api_error(exc) or str(exc)
        return QuotaExceededError(msg.replace("**", ""))
    return exc
