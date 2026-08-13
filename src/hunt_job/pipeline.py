"""Code-orchestrated job-match pipeline.

Simplified funnel (one deterministic path, one Sonnet fallback):

  1  profile   — Haiku, cached per CV hash
  2  search    — plan HJ_MAX_QUERIES Serper queries (single shot, no round-2)
  3  verify    — parallel HTTP; drop dead/untrusted links
  4  enrich    — title-rank → top HJ_MAX_CANDIDATES_TO_ENRICH → fetch + Haiku
  5  score     — Haiku sub-scores; select_top_matches (filter + rank + cap)
                 → if matched < HJ_MIN_MATCHED_FOR_FALLBACK: one Sonnet fallback
  6  improve + report — Haiku tips + Jinja2

Knobs: ``hunt_job.settings`` / ``HJ_*`` env vars. Math: ``match.compute_match``
and ``match.select_top_matches`` (auditable, no LLM arithmetic).
"""
from dotenv import load_dotenv

# override=True: .env must win over any stray same-named var already present
# in the process environment (e.g. a shell/session default) — a silent
# fallback to the wrong value here sends the proxy-only API key to the wrong
# base URL and fails with a confusing "API key is invalid" error.
load_dotenv(override=True)

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from hunt_job.schemas import CVProfile, ImproveSuggestions, JobItem, MatchedJob
from hunt_job.settings import reload_settings
from hunt_job.steps import enrich, improve, match, profile as profile_step, report, search, verify
from hunt_job.utils import jobs_store
from hunt_job.utils.cv_parser import validate_cv_text
from hunt_job.utils.llm_client import LLMUsage
from hunt_job.utils.pipeline_tracker import PIPELINE_STAGE_COUNT, write_pipeline_status
from hunt_job.utils.trace import build_trace, save_trace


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
    try:
        sys.__stdout__.write(line + "\n")
    except UnicodeEncodeError:
        # Windows console codepages (cp1252/cp1258) can't encode some
        # Unicode punctuation (e.g. '≤') or Vietnamese diacritics that
        # end up in job titles/CV text — never crash the pipeline over a
        # log line, just degrade the console output.
        enc = getattr(sys.__stdout__, "encoding", None) or "ascii"
        sys.__stdout__.write(line.encode(enc, errors="replace").decode(enc) + "\n")
    sys.__stdout__.flush()
    try:
        with PIPELINE_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _default_on_step(stage: int, label: str) -> None:
    write_pipeline_status(stage, running=stage < PIPELINE_STAGE_COUNT)


def _log_selection_audit(scored: list[MatchedJob], audit: dict) -> None:
    min_score = audit["min_score"]
    for m in scored:
        if m.match_score < min_score:
            reason = (m.match_reason or "")[:80]
            _tlog(f"  dropped: {m.job.title[:50]!r} score={m.match_score} reason={reason}")
    _tlog(
        f"  scored={audit['scored']} kept_strong={audit['kept_strong']} "
        f"dropped={audit['dropped']} returned={audit['returned']}"
        + (" (weak fallback)" if audit["weak_fallback"] else "")
    )


# Back-compat alias used by smoke_test
def needs_quality_fallback(matched_count: int) -> bool:
    return match.needs_sonnet_fallback(matched_count)


def run_pipeline(
    cv_text: str,
    location: str = "Ho Chi Minh City, Vietnam",
    job_preferences: str = "No specific preferences",
    on_step: Callable[[int, str], None] | None = None,
) -> PipelineResult:
    """Run the full pipeline. Raises ValueError for an invalid CV."""
    cfg = reload_settings()

    _reset_pipeline_log()
    start = time.perf_counter()
    result = PipelineResult()
    notify = on_step or _default_on_step

    ok, msg = validate_cv_text(cv_text)
    if not ok:
        raise ValueError(f"Invalid CV — stopping pipeline to avoid wasting API quota. {msg}")

    _tlog(f"config: {cfg.summary()}")

    # Stage 1 — CV profile (cached)
    _tlog("stage 1/6: CV profile (Haiku, cached per CV hash)")
    cv_profile, usages = profile_step.build_profile(cv_text)
    result.profile = cv_profile
    result.usages.extend(usages)
    _tlog(f"  profile: {cv_profile.domain} / {cv_profile.experience_level} "
          f"/ titles={cv_profile.title_groups}"
          + ("  [cache hit — 0 LLM calls]" if not usages else ""))
    notify(1, "CV profile")

    # Stage 2 — single-shot Serper (over-provision queries; no round-2)
    queries = search.plan_queries(cv_profile, location, limit=cfg.max_queries)
    _tlog(f"stage 2/6: {len(queries)} parallel Serper searches")
    for q in queries:
        _tlog(f"  query: {q}")
    outcome = search.run_searches(queries)
    result.errors.extend(outcome.errors)
    _tlog(f"  {len(outcome.candidates)} unique candidates "
          f"({sum(c.seen_before for c in outcome.candidates)} seen in previous runs)")
    notify(2, "Search")

    # Stage 3 — verify
    _tlog("stage 3/6: parallel link verification")
    candidates = _verified_candidates(outcome.candidates)
    _tlog(f"  {len(candidates)} candidates with live, trusted links")

    ranked_candidates = search.rank_by_title_relevance(candidates, cv_profile)
    candidates = ranked_candidates[: cfg.max_candidates_to_enrich]
    _tlog(f"  enriching top {len(candidates)} by title relevance")

    # Stage 4 — enrich
    _tlog(f"stage 4/6: fetching {len(candidates)} pages + Haiku extraction")
    enrich.fetch_pages(candidates)
    jobs, usages = enrich.extract_jobs(candidates, job_preferences)
    result.usages.extend(usages)
    _tlog(f"  {len(jobs)} open jobs extracted")

    try:
        jobs_store.record_jobs(jobs)
    except Exception as exc:
        result.errors.append(f"jobs_store: {exc}")
    notify(3, "Verify + extract")

    # Stage 5 — score all → select top N; one Sonnet fallback if still thin
    _tlog(f"stage 5/6: scoring {len(jobs)} jobs (Haiku, batched)")
    scored, usages = match.score_jobs(jobs, cv_profile, job_preferences)
    result.usages.extend(usages)
    matched, weak_fallback, audit = match.select_top_matches(scored)
    _log_selection_audit(scored, audit)

    if match.needs_sonnet_fallback(len(matched)):
        needed = max(0, cfg.target_jobs - len(matched))
        _tlog(f"  sonnet fallback: only {len(matched)} matched — seeking {needed} more")
        more_jobs, usages = _fallback_enrich(
            cv_profile, location, job_preferences, queries, jobs, needed=needed,
        )
        result.usages.extend(usages)
        if more_jobs:
            jobs.extend(more_jobs)
            try:
                jobs_store.record_jobs(more_jobs)
            except Exception as exc:
                result.errors.append(f"jobs_store: {exc}")
            extra_scored, usages = match.score_jobs(
                more_jobs, cv_profile, job_preferences,
            )
            result.usages.extend(usages)
            scored = scored + extra_scored
            matched, weak_fallback, audit = match.select_top_matches(scored)
            _log_selection_audit(scored, audit)
            _tlog(f"  sonnet fallback added {len(more_jobs)} jobs")
        else:
            _tlog("  sonnet fallback: no new candidates")

    result.matched = matched
    if weak_fallback:
        _tlog(f"  no job scored >= {cfg.min_match_score}% — keeping "
              f"{len(matched)} weak fallback(s)")
    else:
        _tlog(f"  {len(matched)} jobs scored >= {cfg.min_match_score}%")
    notify(4, "Match scoring")

    # Stage 6 — improve + report
    _tlog("stage 6/6: CV improvements + report")
    try:
        improvements, usages = improve.suggest_improvements(cv_profile, matched)
        result.usages.extend(usages)
    except Exception as exc:
        result.errors.append(f"improve: {exc}")
        improvements = ImproveSuggestions()
    result.improvements = improvements

    weak_note = ""
    if weak_fallback:
        weak_note = (
            f"No posting scored above {cfg.min_match_score}% match — showing the "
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
    _log_stage_usage(result.usages)
    _tlog(f"done: {len(matched)} matched jobs, {total_tokens:,} tokens, "
          f"{result.elapsed_seconds:.1f}s")

    try:
        trace = build_trace(
            location=location,
            job_preferences=job_preferences,
            config_summary=cfg.summary(),
            profile=cv_profile,
            queries=queries,
            candidates=ranked_candidates,
            enriched_count=len(candidates),
            jobs=jobs,
            scored=scored,
            selection_audit=audit,
            matched=matched,
            weak_fallback=weak_fallback,
            errors=result.errors,
            elapsed_seconds=result.elapsed_seconds,
        )
        save_trace(trace)
    except Exception as exc:
        result.errors.append(f"trace: {exc}")

    return result


def _log_stage_usage(usages: list[LLMUsage]) -> None:
    """Break down prompt/completion tokens and call count per pipeline stage."""
    if not usages:
        return
    by_stage: dict[str, dict[str, int]] = {}
    for u in usages:
        stage = u.stage or "unknown"
        bucket = by_stage.setdefault(stage, {"calls": 0, "prompt": 0, "completion": 0})
        bucket["calls"] += 1
        bucket["prompt"] += u.prompt_tokens
        bucket["completion"] += u.completion_tokens
    for stage, b in sorted(by_stage.items(), key=lambda kv: -(kv[1]["prompt"] + kv[1]["completion"])):
        total = b["prompt"] + b["completion"]
        _tlog(
            f"  token breakdown: {stage:<10} calls={b['calls']:<3} "
            f"prompt={b['prompt']:>7,} completion={b['completion']:>7,} total={total:>7,}"
        )

    # Persist the over-max_tokens diagnostic (llm_client only print()s it,
    # which is lost once the terminal scrolls) — one sample per stage is
    # enough to see the pattern without flooding the log.
    seen_stage_notes: set[str] = set()
    for u in usages:
        if not u.note or u.stage in seen_stage_notes:
            continue
        seen_stage_notes.add(u.stage)
        _tlog(f"  diagnostic [{u.stage or 'unknown'}]: {u.note}")


def _fallback_enrich(
    cv_profile: CVProfile,
    location: str,
    job_preferences: str,
    queries: list[str],
    existing_jobs: list[JobItem],
    *,
    needed: int,
) -> tuple[list[JobItem], list[LLMUsage]]:
    """Run Sonnet researcher, verify, fetch, and extract additional jobs."""
    from hunt_job import settings as settings_mod
    from hunt_job.steps.research_fallback import find_more_candidates

    if needed <= 0:
        return [], []

    usages: list[LLMUsage] = []
    extra, fb_usages = find_more_candidates(
        cv_profile, location,
        needed=needed,
        exclude_urls={j.link for j in existing_jobs},
        tried_queries=queries,
        preferences=job_preferences,
    )
    usages.extend(fb_usages)
    if not extra:
        return [], usages

    extra = _verified_candidates(extra)[: settings_mod.settings.max_candidates_to_enrich]
    enrich.fetch_pages(extra)
    more_jobs, extract_usages = enrich.extract_jobs(extra, job_preferences)
    usages.extend(extract_usages)
    return more_jobs, usages


def _verified_candidates(candidates: list) -> list:
    """Keep only candidates whose links are confirmed live on a trusted board."""
    statuses = verify.verify_links([c.url for c in candidates])
    kept = []
    for c in candidates:
        status = statuses.get(c.url)
        if status and status.valid and status.trusted:
            c.link_verified = True
            kept.append(c)
    return kept
