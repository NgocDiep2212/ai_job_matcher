"""Structured per-run trace — the observability layer eval/debugging needs.

``outputs/pipeline.log`` is a human-readable, truncated, overwritten-every-run
text log (see ``pipeline._tlog``): it only prints *dropped* jobs, cuts titles/
reasons to 80 chars, and never carries the raw LLM sub-scores
(``skill_overlap`` / ``role_fit`` / ``preference_alignment``) for a scored job.
``enrich.py``'s per-job diagnostics go through plain ``print()`` and never
reach the log file at all.

That is enough to watch a run scroll by, but not enough to build eval
fixtures or debug a ranking failure after the fact — you cannot see the full
candidate list, the full scored list, or *why* a specific job ranked where it
did. ``build_trace`` / ``save_trace`` dump exactly that, once per run, to
``outputs/run_trace.json`` — full-fidelity, structured, and machine-readable
so it can also be replayed as an eval fixture.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from hunt_job.schemas import CVProfile, JobItem, MatchedJob

DEFAULT_TRACE_PATH = os.path.join("outputs", "run_trace.json")


def build_trace(
    *,
    location: str,
    job_preferences: str,
    config_summary: str,
    profile: CVProfile,
    queries: list[str],
    candidates: list[Any],
    enriched_count: int,
    jobs: list[JobItem],
    scored: list[MatchedJob],
    selection_audit: dict,
    matched: list[MatchedJob],
    weak_fallback: bool,
    errors: list[str],
    elapsed_seconds: float,
) -> dict:
    """Assemble one run's full intermediate state into a JSON-serializable dict.

    ``candidates`` is the verified + title-ranked list (pre-slice, descending
    relevance) so the trace shows both what was sent to enrich (the first
    ``enriched_count`` entries) and what was ranked below the cutoff and
    never looked at.

    ``scored`` is the *unfiltered* output of ``match.score_jobs`` — every job
    that got a score, not just the ones that cleared ``min_match_score`` — so
    a ranking eval can see the full ordering, not just the survivors.
    """
    return {
        "meta": {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "location": location,
            "job_preferences": job_preferences,
            "config": config_summary,
            "elapsed_seconds": round(elapsed_seconds, 2),
            "errors": errors,
        },
        "profile": profile.model_dump(),
        "search": {
            "queries": queries,
            "candidates": [
                {
                    "url": c.url,
                    "title": c.title,
                    "snippet": c.snippet,
                    "relevance_score": c.relevance_score,
                    "seen_before": c.seen_before,
                    "sent_to_enrich": i < enriched_count,
                }
                for i, c in enumerate(candidates)
            ],
        },
        "jobs": [j.model_dump() for j in jobs],
        "scores": [
            {
                "title": m.job.title,
                "link": m.job.link,
                "match_score": m.match_score,
                "apply_probability": m.apply_probability,
                "skill_overlap": m.skill_overlap,
                "role_fit": m.role_fit,
                "preference_alignment": m.preference_alignment,
                "hard_skill_gaps": m.hard_skill_gaps,
                "soft_mismatches": m.soft_mismatches,
                "match_reason": m.match_reason,
                "top_missing_skill": m.top_missing_skill,
                "matched_skills": m.matched_skills,
            }
            for m in scored
        ],
        "selection": {
            **selection_audit,
            "weak_fallback": weak_fallback,
            "matched_links": [m.job.link for m in matched],
        },
    }


def save_trace(trace: dict, path: str = DEFAULT_TRACE_PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(trace, f, ensure_ascii=False, indent=2)
