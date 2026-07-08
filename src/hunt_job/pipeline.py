"""Code-orchestrated job-match pipeline.

Replaces the 5-agent CrewAI crew with:

  Stage 1  profile   — 1 Haiku call (cached per CV hash + prompt version)
  Stage 2  search    — deterministic query planner + parallel Serper searches
  Stage 3  verify    — parallel HTTP link checks (no LLM), dead-link cache
  Stage 4  enrich    — parallel page fetch + batched Haiku field extraction
  Stage 4b fallback  — Sonnet research agent, ONLY if too few verified jobs
  Stage 5  score     — batched Haiku sub-scores; weighted math in code
  Stage 6  improve   — 1 Haiku call (suggestions + report prose)
  Stage 7  report    — Jinja2 template, zero LLM, byte-exact links

Only the fallback researcher is an agent; everything else is a direct LLM call
or plain code, so token cost and latency drop sharply and links can never be
corrupted by LLM re-copying.
"""
from dotenv import load_dotenv

load_dotenv()

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from hunt_job.schemas import CVProfile, ImproveSuggestions, JobItem, MatchedJob
from hunt_job.steps import enrich, improve, match, profile as profile_step, report, search, verify
from hunt_job.utils import jobs_store
from hunt_job.utils.cv_parser import validate_cv_text
from hunt_job.utils.llm_client import LLMUsage
from hunt_job.utils.pipeline_tracker import PIPELINE_STAGE_COUNT, write_pipeline_status

TARGET_JOBS = 10
MIN_JOBS_BEFORE_FALLBACK = 7
MAX_CANDIDATES_TO_ENRICH = 50


@dataclass
class PipelineResult:
    report_md: str = ""
    profile: CVProfile | None = None
    matched: list[MatchedJob] = field(default_factory=list)
    improvements: ImproveSuggestions | None = None
    usages: list[LLMUsage] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    @property
    def raw(self) -> str:  # drop-in for CrewOutput.raw
        return self.report_md


# ── Dev log file (outputs/ is gitignored) ─────────────────────────────────────
PIPELINE_LOG_PATH = Path("outputs/pipeline.log")
_t0 = time.monotonic()


def _reset_pipeline_log() -> None:
    """Truncate the log file at the start of each run."""
    global _t0
    _t0 = time.monotonic()
    PIPELINE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    PIPELINE_LOG_PATH.write_text("", encoding="utf-8")


def _tlog(msg: str) -> None:
    elapsed = time.monotonic() - _t0
    line = f"[{elapsed:6.1f}s] {msg}"
    sys.__stdout__.write(line + "\n")
    sys.__stdout__.flush()
    try:
        with PIPELINE_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _default_on_step(stage: int, label: str) -> None:
    write_pipeline_status(stage, running=stage < PIPELINE_STAGE_COUNT)


def run_pipeline(
    cv_text: str,
    location: str = "Ho Chi Minh City, Vietnam",
    job_preferences: str = "No specific preferences",
    on_step: Callable[[int, str], None] | None = None,
) -> PipelineResult:
    """Run the full pipeline. Raises ValueError for an invalid CV."""
    _reset_pipeline_log()
    start = time.perf_counter()
    result = PipelineResult()
    notify = on_step or _default_on_step

    ok, msg = validate_cv_text(cv_text)
    if not ok:
        raise ValueError(f"Invalid CV — stopping pipeline to avoid wasting API quota. {msg}")

    # Stage 1 — CV profile (cached)
    _tlog("stage 1/5: CV profile (Haiku, cached per CV hash)")
    cv_profile, usages = profile_step.build_profile(cv_text)
    result.profile = cv_profile
    result.usages.extend(usages)
    _tlog(f"  profile: {cv_profile.domain} / {cv_profile.experience_level} "
          f"/ titles={cv_profile.title_groups}"
          + ("  [cache hit — 0 LLM calls]" if not usages else ""))
    notify(1, "CV profile")

    # Stage 2 — deterministic queries, parallel searches (primary title prioritized)
    all_queries = search.plan_queries(cv_profile, location, limit=search.MAX_QUERIES * 2)
    queries = all_queries[:search.MAX_QUERIES]
    _tlog(f"stage 2/5: {len(queries)} parallel Serper searches")
    for q in queries:
        _tlog(f"  query: {q}")
    outcome = search.run_searches(queries)
    result.errors.extend(outcome.errors)
    _tlog(f"  {len(outcome.candidates)} unique candidates "
          f"({sum(c.seen_before for c in outcome.candidates)} seen in previous runs)")
    notify(2, "Search")

    # Stage 3 — parallel link verification (code, not LLM). Broken/unreachable
    # links are dropped outright; a second search round compensates.
    _tlog("stage 3/5: parallel link verification")
    candidates = _verified_candidates(outcome.candidates)
    _tlog(f"  {len(candidates)} candidates with live, trusted links")

    round2_queries = [q for q in all_queries[len(queries):] if q not in queries]
    if len(candidates) < TARGET_JOBS and round2_queries:
        _tlog(f"  only {len(candidates)} verified — running {len(round2_queries)} more searches")
        for q in round2_queries:
            _tlog(f"  query: {q}")
        outcome2 = search.run_searches(round2_queries)
        result.errors.extend(outcome2.errors)
        known = {c.url for c in candidates}
        fresh = [c for c in outcome2.candidates if c.url not in known]
        extra_verified = _verified_candidates(fresh)
        candidates.extend(extra_verified)
        queries = queries + round2_queries
        _tlog(f"  round 2 added {len(extra_verified)} verified candidates "
              f"(total {len(candidates)})")

    # Prefer postings whose title/snippet match the primary target title before
    # we spend LLM tokens enriching/scoring them.
    candidates = search.rank_by_title_relevance(candidates, cv_profile)
    candidates = candidates[:MAX_CANDIDATES_TO_ENRICH]
    _tlog(f"  enriching top {len(candidates)} by title relevance")
    _tlog(f"stage 3/5: fetching {len(candidates)} pages + Haiku extraction")
    enrich.fetch_pages(candidates)
    jobs, usages = enrich.extract_jobs(candidates, job_preferences)
    result.usages.extend(usages)
    _tlog(f"  {len(jobs)} open jobs extracted")

    # Stage 4b — Sonnet gap-filler agent, only when needed
    if len(jobs) < MIN_JOBS_BEFORE_FALLBACK:
        _tlog(f"  only {len(jobs)} jobs — invoking Sonnet fallback researcher")
        from hunt_job.steps.research_fallback import find_more_candidates

        extra, usages = find_more_candidates(
            cv_profile, location,
            needed=TARGET_JOBS - len(jobs),
            exclude_urls={j.link for j in jobs},
            tried_queries=queries,
            preferences=job_preferences,
        )
        result.usages.extend(usages)
        if extra:
            extra = _verified_candidates(extra)[:MAX_CANDIDATES_TO_ENRICH]
            enrich.fetch_pages(extra)
            more_jobs, usages = enrich.extract_jobs(extra, job_preferences)
            result.usages.extend(usages)
            jobs.extend(more_jobs)
            _tlog(f"  fallback added {len(more_jobs)} jobs")

    jobs = enrich.sort_jobs_newest_first(jobs)[:TARGET_JOBS]
    try:
        jobs_store.record_jobs(jobs)
    except Exception as exc:
        result.errors.append(f"jobs_store: {exc}")
    notify(3, "Verify + extract")

    # Stage 5 — scoring (LLM sub-scores, math in code)
    _tlog(f"stage 4/5: scoring {len(jobs)} jobs (Haiku, batched)")
    matched, usages = match.score_jobs(jobs, cv_profile, job_preferences)
    result.usages.extend(usages)
    matched, weak_fallback = match.filter_weak_matches(matched)
    result.matched = matched
    if weak_fallback:
        _tlog(f"  no job scored >= {match.MIN_MATCH_SCORE}% — keeping "
              f"{len(matched)} weak fallback(s)")
    else:
        _tlog(f"  {len(matched)} jobs scored >= {match.MIN_MATCH_SCORE}%")
    notify(4, "Match scoring")

    # Stage 6 — improvement suggestions + report prose
    _tlog("stage 5/5: CV improvements + report")
    try:
        improvements, usages = improve.suggest_improvements(cv_profile, matched)
        result.usages.extend(usages)
    except Exception as exc:
        result.errors.append(f"improve: {exc}")
        improvements = ImproveSuggestions()
    result.improvements = improvements

    # Stage 7 — deterministic report (no LLM)
    weak_note = ""
    if weak_fallback:
        weak_note = (
            f"No posting scored above {match.MIN_MATCH_SCORE}% match — showing the "
            "closest weak matches. Broaden preferences or refresh the CV title focus."
        )
    elif not matched:
        weak_note = (
            "No relevant live postings were found for the primary target titles. "
            "Try a wider location or different preferences."
        )
    result.report_md = report.build_report(
        matched, cv_profile, improvements,
        job_preferences=job_preferences,
        unverified_note=weak_note,
    )
    report.save_report(result.report_md)
    notify(5, "Report")

    result.elapsed_seconds = time.perf_counter() - start
    total_tokens = sum(u.total_tokens for u in result.usages)
    _tlog(f"done: {len(matched)} matched jobs, {total_tokens:,} tokens, "
          f"{result.elapsed_seconds:.1f}s")
    return result


def _verified_candidates(candidates: list) -> list:
    """Keep only candidates whose links are confirmed live (2xx/3xx) on a
    trusted job board.

    Anything we cannot open — 404/410, 403 walls, connection errors — is
    dropped: in practice these URLs are usually broken or junk search results,
    and shipping them in the report wastes the candidate's time. The pipeline
    compensates with a second search round and the fallback researcher.
    Only confirmed-dead links (404/410) are cached in the jobs store, so a
    board that merely rate-limited us today will be retried on the next run.
    """
    statuses = verify.verify_links([c.url for c in candidates])
    kept = []
    for c in candidates:
        status = statuses.get(c.url)
        if status and status.valid and status.trusted:
            c.link_verified = True
            kept.append(c)
    return kept
