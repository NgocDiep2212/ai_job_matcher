"""Stage 4 — match scoring.

The LLM only judges (sub-scores per criterion); all arithmetic — the weighted
match score and apply-probability adjustments — is computed in code, because
LLMs are unreliable calculators.
"""
from __future__ import annotations

from hunt_job.schemas import CVProfile, JobItem, JobScore, JobScoreList, MatchedJob
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

WEIGHT_SKILL = 0.40
WEIGHT_ROLE = 0.35
WEIGHT_PREFERENCE = 0.25

JOBS_PER_LLM_CALL = 6
# Jobs below this match% are poor fits (wrong stack/seniority) and should not
# appear as "top matches". If nothing clears the bar we keep a tiny fallback.
MIN_MATCH_SCORE = 50
WEAK_FALLBACK_COUNT = 2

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
    """(match_score, apply_probability) from sub-scores — deterministic math."""
    def clamp(v: int) -> int:
        return max(0, min(100, int(v)))

    match = round(
        WEIGHT_SKILL * clamp(score.skill_overlap)
        + WEIGHT_ROLE * clamp(score.role_fit)
        + WEIGHT_PREFERENCE * clamp(score.preference_alignment)
    )

    prob = float(match)
    if score.salary_above_expectation:
        prob += 5
    prob -= 10 * max(0, score.hard_skill_gaps)
    prob -= 5 * max(0, score.soft_mismatches)
    prob = max(0, min(95, round(prob)))

    return match, int(prob)


def score_jobs(
    jobs: list[JobItem],
    profile: CVProfile,
    preferences: str,
) -> tuple[list[MatchedJob], list[LLMUsage]]:
    """Score all jobs (batched LLM calls) and return them sorted by match score."""
    matched: list[MatchedJob] = []
    usages: list[LLMUsage] = []

    for start in range(0, len(jobs), JOBS_PER_LLM_CALL):
        batch = jobs[start:start + JOBS_PER_LLM_CALL]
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
            # Guard against the LLM inventing skills that weren't in the job's
            # required_skills list — keep only verbatim (case-insensitive) matches.
            required_lower = {s.strip().lower() for s in job.required_skills}
            matched_skills = [
                s for s in score.matched_skills
                if s.strip().lower() in required_lower
            ]
            matched.append(MatchedJob(
                job=job,
                match_score=match_score,
                apply_probability=apply_prob,
                match_reason=score.match_reason,
                top_missing_skill=score.top_missing_skill or "None",
                matched_skills=matched_skills,
            ))

    matched.sort(key=lambda m: m.match_score, reverse=True)
    return matched, usages


def filter_weak_matches(
    matched: list[MatchedJob],
    *,
    min_score: int = MIN_MATCH_SCORE,
    fallback_count: int = WEAK_FALLBACK_COUNT,
) -> tuple[list[MatchedJob], bool]:
    """Drop low-score jobs so the report is not filled with irrelevant roles.

    Returns (kept, used_weak_fallback). When every job scores below the bar we
    keep the best few so the report is not empty, and flag the fallback so the
    caller can warn the user.
    """
    if not matched:
        return [], False
    strong = [m for m in matched if m.match_score >= min_score]
    if strong:
        return strong, False
    return matched[: max(0, fallback_count)], True
