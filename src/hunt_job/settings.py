"""Central pipeline knobs — env-overridable, single source of truth.

All funnel / scoring thresholds that operators tune live here (prefix ``HJ_``).
Stage modules import from this file instead of hard-coding magic numbers so
behavior is auditable: log ``settings.summary()`` at pipeline start, change
``.env`` without editing code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


@dataclass(frozen=True)
class PipelineSettings:
    """Immutable snapshot of knobs for one process / test."""

    # Funnel capacity (deterministic path — over-provision, then re-rank)
    max_queries: int = 16
    results_per_query: int = 10
    max_candidates_to_enrich: int = 30
    target_jobs: int = 10

    # Single Sonnet fallback trigger (after score). Aspiration ≠ SLA:
    # TARGET_JOBS is the report cap; fallback only when strong matches are scarce.
    min_matched_for_fallback: int = 5

    # Match math (LLM judges sub-scores; code does arithmetic)
    min_match_score: int = 50
    weak_fallback_count: int = 2
    weight_skill: float = 0.40
    weight_role: float = 0.35
    weight_preference: float = 0.25

    # Batching (cost / latency vs token limits)
    enrich_jobs_per_llm_call: int = 4
    score_jobs_per_llm_call: int = 6

    def summary(self) -> str:
        return (
            f"queries={self.max_queries} results/q={self.results_per_query} "
            f"enrich≤{self.max_candidates_to_enrich} target={self.target_jobs} "
            f"min_match={self.min_match_score}% fallback_if_matched<{self.min_matched_for_fallback} "
            f"weights={self.weight_skill}/{self.weight_role}/{self.weight_preference}"
        )


def load_settings() -> PipelineSettings:
    """Read ``HJ_*`` env vars once. Call after ``load_dotenv()``."""
    s = PipelineSettings(
        max_queries=_env_int("HJ_MAX_QUERIES", 16),
        results_per_query=_env_int("HJ_RESULTS_PER_QUERY", 10),
        max_candidates_to_enrich=_env_int("HJ_MAX_CANDIDATES_TO_ENRICH", 30),
        target_jobs=_env_int("HJ_TARGET_JOBS", 10),
        min_matched_for_fallback=_env_int("HJ_MIN_MATCHED_FOR_FALLBACK", 5),
        min_match_score=_env_int("HJ_MIN_MATCH_SCORE", 50),
        weak_fallback_count=_env_int("HJ_WEAK_FALLBACK_COUNT", 2),
        weight_skill=_env_float("HJ_WEIGHT_SKILL", 0.40),
        weight_role=_env_float("HJ_WEIGHT_ROLE", 0.35),
        weight_preference=_env_float("HJ_WEIGHT_PREFERENCE", 0.25),
        enrich_jobs_per_llm_call=_env_int("HJ_ENRICH_JOBS_PER_LLM_CALL", 4),
        score_jobs_per_llm_call=_env_int("HJ_SCORE_JOBS_PER_LLM_CALL", 6),
    )
    wsum = s.weight_skill + s.weight_role + s.weight_preference
    if abs(wsum - 1.0) > 1e-6:
        raise ValueError(
            f"HJ_WEIGHT_* must sum to 1.0 (got {wsum:.4f}). "
            "Check HJ_WEIGHT_SKILL / ROLE / PREFERENCE."
        )
    if not (0 <= s.min_match_score <= 100):
        raise ValueError(f"HJ_MIN_MATCH_SCORE must be 0–100 (got {s.min_match_score})")
    if s.target_jobs < 1:
        raise ValueError("HJ_TARGET_JOBS must be >= 1")
    if s.max_queries < 1:
        raise ValueError("HJ_MAX_QUERIES must be >= 1")
    return s


# Module-level defaults loaded at import. Pipeline reloads after dotenv in run_pipeline
# if needed; tests can patch ``hunt_job.settings.settings``.
settings: PipelineSettings = load_settings()


def reload_settings() -> PipelineSettings:
    """Re-read env (e.g. after load_dotenv in pipeline entry)."""
    global settings
    settings = load_settings()
    return settings
