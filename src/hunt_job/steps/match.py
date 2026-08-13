"""Stage 4 — match scoring.

The LLM only judges (sub-scores per criterion); all arithmetic — the weighted
match score, apply-probability, filter, and top-N cap — is computed in code
via ``settings`` so operators can tune thresholds without editing formulas.
"""
from __future__ import annotations

from hunt_job.schemas import CVProfile, JobItem, JobScore, JobScoreList, MatchedJob
from hunt_job import settings as settings_mod
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

# Back-compat names for imports; prefer settings_mod.settings at runtime.
MIN_MATCH_SCORE = settings_mod.settings.min_match_score
WEAK_FALLBACK_COUNT = settings_mod.settings.weak_fallback_count
WEIGHT_SKILL = settings_mod.settings.weight_skill
WEIGHT_ROLE = settings_mod.settings.weight_role
WEIGHT_PREFERENCE = settings_mod.settings.weight_preference

_SCORE_PROMPT = """\
Score each job below against the candidate profile. Return ONLY a JSON object.

Candidate profile:
---
{profile}
---

Candidate preferences: {preferences}

Format:
{
  "scores": [
    {
      "index": 0,
      "skill_overlap": 0-100,
      "role_fit": 0-100,
      "preference_alignment": 0-100,
      "salary_above_expectation": false,
      "hard_skill_gaps": 0,
      "soft_mismatches": 0,
      "match_reason": "1 concise sentence — the primary driver of the score",
      "top_missing_skill": "single most critical missing skill, or 'None'",
      "matched_skills": ["required skills the candidate has, copied verbatim"]
    }
  ]
}

Scoring criteria:
- skill_overlap: how many of the job's required skills the candidate has;
  give partial credit for closely related skills (e.g. "LangChain" satisfies
  "AI framework experience"). Derive strictly from the profile — never inflate.
  Anchors:
  - 90–100: nearly all required skills (incl. close equivalents)
  - 60–75: core skills present, missing 1–2 important ones
  - 30–50: partial overlap, wrong primary stack
  - 0–20: different domain
  If this job's "Required skills" is "not stated" (extraction found nothing —
  page was blocked or empty), you cannot verify overlap from evidence. Do NOT
  infer a high score from the title alone: score skill_overlap ≤ 35, set
  hard_skill_gaps=0 (unknown ≠ gap), and say "insufficient data extracted from
  posting" as the match_reason instead of guessing at fit.
- role_fit: does the title/category align with the candidate's level and domain?
  Higher when the role is a natural next step or lateral move.
- preference_alignment: match against the stated preferences (salary, work mode,
  company type, seniority). Score 50 (neutral) for any criterion not stated in
  the job or not present in preferences. Only go below 50 when the job clearly
  conflicts with a stated preference; above 50 when it clearly satisfies one.
- hard_skill_gaps: count of required skills with NO profile equivalent (not partial
  credit). Must be consistent with skill_overlap (high overlap ⇒ few/zero gaps).
- soft_mismatches: count of wrong-seniority or wrong-work-mode mismatches.
- salary_above_expectation: true ONLY when (1) preferences explicitly state a
  salary/budget expectation AND (2) the job states a salary clearly above that
  expectation. Otherwise false — never invent an expected salary from level alone.
- top_missing_skill: the single most important required skill that is COMPLETELY absent
  from the candidate's profile. Use 'None' ONLY when skill_overlap >= 90 AND the
  candidate genuinely has every required skill listed. If the job lists any required
  skills and skill_overlap is below 90, you MUST name a concrete missing skill
  (e.g. "LangChain", "RPA tooling", "TypeScript") — do not default to 'None'.
- matched_skills: the subset of THIS job's "Required skills" (see job block below)
  that the candidate has, including close equivalents (same judgment as skill_overlap).
  Copy each entry EXACTLY as it appears in "Required skills" — do not paraphrase,
  reorder words, or invent skills that were not listed. Empty list if none match.

Jobs:
{jobs}

Return JSON only, one entry per job using its exact "index":"""


def _job_block(idx: int, job: JobItem) -> str:
    return (
        f"--- Job index={idx} ---\n"
        f"Title: {job.title}\n"
        f"Company: {job.company}\n"
        f"Category: {job.job_category}\n"
        f"Location: {job.location}\n"
        f"Salary: {job.salary or 'not stated'}\n"
        f"Required skills: {', '.join(job.required_skills) or 'not stated'}\n"
        f"Benefits: {job.benefits or 'not stated'}"
    )


def compute_match(score: JobScore) -> tuple[int, int]:
    """(match_score, apply_probability) from sub-scores — deterministic math.

    Formula (tunable via HJ_WEIGHT_* / documented here for audit):
      match = round(w_skill*skill + w_role*role + w_pref*pref)   # each clamped 0–100
      prob  = match
            + 5  if salary_above_expectation
            - 10 * hard_skill_gaps
            - 5  * soft_mismatches
      prob  = clamp(prob, 0, 95)
    """
    def clamp(v: int) -> int:
        return max(0, min(100, int(v)))

    s = settings_mod.settings
    match = round(
        s.weight_skill * clamp(score.skill_overlap)
        + s.weight_role * clamp(score.role_fit)
        + s.weight_preference * clamp(score.preference_alignment)
    )

    prob = float(match)
    if score.salary_above_expectation:
        prob += 5
    prob -= 10 * max(0, score.hard_skill_gaps)
    prob -= 5 * max(0, score.soft_mismatches)
    prob = max(0, min(95, round(prob)))

    return match, int(prob)


def apply_low_confidence_cap(job: JobItem, match_score: int, apply_prob: int) -> tuple[int, int]:
    """Cap scores for a job where enrich extracted nothing beyond the search
    title (no required_skills AND no company — usually a blocked/empty page).

    Without this, a title-only role_fit could push a data-free posting past
    the strong-match bar and it would misleadingly look like a confident
    70%+ match in the report. Leaves the score untouched otherwise.
    """
    if job.required_skills or job.company:
        return match_score, apply_prob
    cap = settings_mod.settings.min_match_score - 1
    return min(match_score, cap), min(apply_prob, cap)


def filter_verbatim_matched_skills(job: JobItem, matched_skills: list[str]) -> list[str]:
    """Guard against the LLM inventing skills that weren't in the job's
    required_skills list — keep only verbatim (case-insensitive) matches.
    """
    required_lower = {s.strip().lower() for s in job.required_skills}
    return [s for s in matched_skills if s.strip().lower() in required_lower]


def score_jobs(
    jobs: list[JobItem],
    profile: CVProfile,
    preferences: str,
) -> tuple[list[MatchedJob], list[LLMUsage]]:
    """Score all jobs (batched LLM calls) and return them sorted by match score."""
    matched: list[MatchedJob] = []
    usages: list[LLMUsage] = []
    batch_size = settings_mod.settings.score_jobs_per_llm_call

    for start in range(0, len(jobs), batch_size):
        batch = jobs[start:start + batch_size]
        jobs_text = "\n\n".join(_job_block(i, j) for i, j in enumerate(batch))
        prompt = (
            _SCORE_PROMPT
            .replace("{profile}", profile.to_prompt_block())
            .replace("{preferences}", preferences or "No specific preferences")
            .replace("{jobs}", jobs_text)
        )
        try:
            score_list, batch_usages = chat_model(
                prompt, JobScoreList, model=MODEL_CHEAP, max_tokens=2000, temperature=0.1,
                stage="score",
            )
            usages.extend(batch_usages)
        except Exception as exc:
            print(f"[match] scoring batch failed, skipping {len(batch)} jobs: {exc}")
            continue

        for score in score_list.scores:
            if not (0 <= score.index < len(batch)):
                continue
            match_score, apply_prob = compute_match(score)
            job = batch[score.index]
            match_score, apply_prob = apply_low_confidence_cap(job, match_score, apply_prob)
            matched_skills = filter_verbatim_matched_skills(job, score.matched_skills)
            matched.append(MatchedJob(
                job=job,
                match_score=match_score,
                apply_probability=apply_prob,
                match_reason=score.match_reason,
                top_missing_skill=score.top_missing_skill or "None",
                matched_skills=matched_skills,
                skill_overlap=score.skill_overlap,
                role_fit=score.role_fit,
                preference_alignment=score.preference_alignment,
                hard_skill_gaps=score.hard_skill_gaps,
                soft_mismatches=score.soft_mismatches,
            ))

    matched.sort(key=lambda m: m.match_score, reverse=True)
    return matched, usages


def filter_weak_matches(
    matched: list[MatchedJob],
    *,
    min_score: int | None = None,
    fallback_count: int | None = None,
) -> tuple[list[MatchedJob], bool]:
    """Drop jobs below min_match_score (settings). Kept for smoke / callers.

    Prefer ``select_top_matches`` in the pipeline — it also caps to target_jobs.
    """
    min_score = settings_mod.settings.min_match_score if min_score is None else min_score
    fallback_count = (
        settings_mod.settings.weak_fallback_count if fallback_count is None else fallback_count
    )
    if not matched:
        return [], False
    strong = [m for m in matched if m.match_score >= min_score]
    if strong:
        return strong, False
    return matched[: max(0, fallback_count)], True


def select_top_matches(
    scored: list[MatchedJob],
    *,
    min_score: int | None = None,
    target: int | None = None,
    weak_count: int | None = None,
) -> tuple[list[MatchedJob], bool, dict]:
    """Filter ≥ min_score, sort by match_score, cap to target_jobs.

    Returns (selected, used_weak_fallback, audit) where ``audit`` is a small
    dict for logging: scored / kept_strong / dropped / returned.
    """
    min_score = settings_mod.settings.min_match_score if min_score is None else min_score
    target = settings_mod.settings.target_jobs if target is None else target
    weak_count = settings_mod.settings.weak_fallback_count if weak_count is None else weak_count

    ordered = sorted(scored, key=lambda m: m.match_score, reverse=True)
    strong = [m for m in ordered if m.match_score >= min_score]
    dropped = len(ordered) - len(strong)

    if strong:
        selected = strong[:target]
        audit = {
            "scored": len(ordered),
            "kept_strong": len(strong),
            "dropped": dropped,
            "returned": len(selected),
            "weak_fallback": False,
            "min_score": min_score,
            "target": target,
        }
        return selected, False, audit

    selected = ordered[: max(0, weak_count)]
    audit = {
        "scored": len(ordered),
        "kept_strong": 0,
        "dropped": len(ordered),
        "returned": len(selected),
        "weak_fallback": True,
        "min_score": min_score,
        "target": target,
    }
    return selected, True, audit


def needs_sonnet_fallback(matched_count: int) -> bool:
    """True when strong matches are too few — single post-score fallback gate."""
    return matched_count < settings_mod.settings.min_matched_for_fallback
