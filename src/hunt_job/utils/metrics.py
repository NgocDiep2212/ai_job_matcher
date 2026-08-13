"""Token & cost accounting for JobMatcher crew runs.

CrewAI only exposes aggregate token usage at the crew level (no per-agent
split), so we cannot attribute tokens to a specific model exactly. We therefore
report a blended estimate (based on the share of work done by the smart tier)
plus all-smart / all-cheap bounds for full transparency.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

DEFAULT_HISTORY_PATH = os.path.join("outputs", "run_history.jsonl")

# USD per token. Source: litellm model_prices (Anthropic, May 2026).
MODEL_PRICING: dict[str, dict[str, float]] = {
    "anthropic/claude-sonnet-4-6": {
        "input": 3e-6,
        "output": 1.5e-5,
        "cache_read": 3e-7,
    },
    "anthropic/claude-haiku-4-5": {
        "input": 1e-6,
        "output": 5e-6,
        "cache_read": 1e-7,
    },
}


def _resolve_pricing(model: str) -> dict[str, float]:
    if model in MODEL_PRICING:
        return MODEL_PRICING[model]
    # Strip provider prefix / region and retry a loose match. Bidirectional
    # substring check: handles both a bare alias ("claude-haiku-4-5") and a
    # dated snapshot ("claude-haiku-4-5-20251001") matching each other —
    # `short in key` alone missed the snapshot case and silently priced it
    # as Sonnet (the fallback below), inflating reported cost ~3x.
    short = model.split("/")[-1]
    for key, price in MODEL_PRICING.items():
        key_short = key.split("/")[-1]
        if short in key_short or key_short in short:
            return price
    # Fall back to Sonnet (conservative / upper bound) if truly unknown.
    return MODEL_PRICING["anthropic/claude-sonnet-4-6"]


def cost_for_model(
    prompt_tokens: int,
    completion_tokens: int,
    cached_prompt_tokens: int,
    model: str,
) -> float:
    """Cost in USD if *all* tokens were billed at `model`'s rate."""
    price = _resolve_pricing(model)
    fresh_input = max(prompt_tokens - cached_prompt_tokens, 0)
    return (
        fresh_input * price["input"]
        + cached_prompt_tokens * price["cache_read"]
        + completion_tokens * price["output"]
    )


@dataclass
class RunMetrics:
    timestamp: str
    prompt_tokens: int
    completion_tokens: int
    cached_prompt_tokens: int
    total_tokens: int
    elapsed_seconds: float
    cost_blended_usd: float
    cost_all_smart_usd: float
    cost_all_cheap_usd: float
    smart_model: str
    cheap_model: str
    smart_fraction: float
    label: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def summarize_run(
    token_usage: Any,
    elapsed_seconds: float,
    smart_model: str = "anthropic/claude-sonnet-4-6",
    cheap_model: str = "anthropic/claude-haiku-4-5",
    smart_fraction: float = 0.65,
    label: str = "",
    extra: dict[str, Any] | None = None,
) -> RunMetrics:
    """Build a RunMetrics record from a crewai UsageMetrics object.

    smart_fraction: estimated share of tokens consumed by the smart-tier (Sonnet) agents.
    Only job_researcher uses Sonnet; it runs ~6 searches + link checks + multi-step
    reasoning, so it dominates token usage (~65%). The remaining 4 Haiku agents handle
    lighter extraction/formatting tasks.
    Actual split is unknown at crew level (CrewAI reports aggregate only), so this is a
    calibrated estimate. True cost lies between cost_all_cheap_usd and cost_all_smart_usd.
    """
    prompt = int(getattr(token_usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(token_usage, "completion_tokens", 0) or 0)
    cached = int(getattr(token_usage, "cached_prompt_tokens", 0) or 0)
    total = int(getattr(token_usage, "total_tokens", prompt + completion) or 0)

    cost_smart = cost_for_model(prompt, completion, cached, smart_model)
    cost_cheap = cost_for_model(prompt, completion, cached, cheap_model)
    f = min(max(smart_fraction, 0.0), 1.0)
    cost_blended = f * cost_smart + (1 - f) * cost_cheap

    return RunMetrics(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_prompt_tokens=cached,
        total_tokens=total,
        elapsed_seconds=round(elapsed_seconds, 2),
        cost_blended_usd=round(cost_blended, 6),
        cost_all_smart_usd=round(cost_smart, 6),
        cost_all_cheap_usd=round(cost_cheap, 6),
        smart_model=smart_model,
        cheap_model=cheap_model,
        smart_fraction=f,
        label=label,
        extra=extra or {},
    )


def summarize_usages(
    usages: list,
    elapsed_seconds: float,
    smart_model: str = "anthropic/claude-sonnet-4-6",
    cheap_model: str = "anthropic/claude-haiku-4-5",
    label: str = "",
    extra: dict[str, Any] | None = None,
) -> RunMetrics:
    """Exact cost accounting from per-call LLMUsage records (see utils.llm_client).

    Unlike summarize_run (which blends an estimated smart/cheap split from
    CrewAI's aggregate counter), every call here is billed at its actual model
    rate. cost_blended_usd therefore holds the EXACT cost.
    """
    prompt = sum(u.prompt_tokens for u in usages)
    completion = sum(u.completion_tokens for u in usages)
    cached = sum(u.cached_prompt_tokens for u in usages)

    exact_cost = sum(
        cost_for_model(
            u.prompt_tokens, u.completion_tokens, u.cached_prompt_tokens,
            u.model or cheap_model,
        )
        for u in usages
    )

    smart_tokens = sum(
        u.total_tokens for u in usages if (u.model or "") == smart_model
    )
    total = prompt + completion
    smart_fraction = (smart_tokens / total) if total else 0.0

    return RunMetrics(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_prompt_tokens=cached,
        total_tokens=total,
        elapsed_seconds=round(elapsed_seconds, 2),
        cost_blended_usd=round(exact_cost, 6),
        cost_all_smart_usd=round(cost_for_model(prompt, completion, cached, smart_model), 6),
        cost_all_cheap_usd=round(cost_for_model(prompt, completion, cached, cheap_model), 6),
        smart_model=smart_model,
        cheap_model=cheap_model,
        smart_fraction=round(smart_fraction, 4),
        label=label,
        extra=extra or {},
    )


def log_run(metrics: RunMetrics, path: str = DEFAULT_HISTORY_PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(metrics), ensure_ascii=False) + "\n")


def load_history(path: str = DEFAULT_HISTORY_PATH) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    records: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return records
