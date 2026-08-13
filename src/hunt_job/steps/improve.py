"""Stage 5 — CV improvement suggestions + report prose (one Haiku call).

Also produces the two prose sections the report template cannot derive from
data (executive summary and action plan), so no separate reporter LLM is needed.
"""
from __future__ import annotations

from hunt_job.schemas import CVProfile, ImproveSuggestions, MatchedJob
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

TOP_JOBS_FOR_IMPROVEMENT = 5

_IMPROVE_PROMPT = """\
You are an ATS-aware career coach. The candidate below is targeting the listed
top-matched jobs. Suggest targeted CV improvements and short report prose.
Return ONLY a JSON object.

Candidate profile:
---
{profile}
---

Top matched jobs:
{jobs}

Format:
{
  "rewritten_bullets": [{"original": "...", "improved": "..."}],
  "missing_skills": ["skill1", "skill2"],
  "keywords_to_add": ["kw1", "kw2"],
  "quick_wins": ["action1", "action2"],
  "executive_summary": "3-4 sentences summarizing the candidate's profile and top opportunities",
  "action_plan": ["step 1", "step 2"]
}

Rules:
- Each array at most 5 items.
- rewritten_bullets: pick real bullets from experience_summary; improve clarity,
  impact, and keyword alignment with top jobs. Do not add tools, titles, or
  metrics not present in the profile — never invent experience.
- missing_skills: only skills required by at least 2 top jobs (or the single top
  job if only one is listed) and absent from the profile.
- keywords_to_add: ATS phrases from top jobs the CV should surface (not new claims).
- quick_wins: actions doable in under 2 hours (reorder bullets, add a keywords
  section, tighten the headline).
- executive_summary: 3–4 sentences — who they are, best-fit roles, 1–2 gaps.
- action_plan: at most 5 concrete application steps.
- If no matched jobs are listed, give general profile polish only: leave
  missing_skills and keywords_to_add empty, and do not invent job-specific advice.

Return JSON only:"""


def suggest_improvements(
    profile: CVProfile,
    matched: list[MatchedJob],
) -> tuple[ImproveSuggestions, list[LLMUsage]]:
    top = matched[:TOP_JOBS_FOR_IMPROVEMENT]
    jobs_text = "\n".join(
        f"- {m.job.title} at {m.job.company} (match {m.match_score}%): "
        f"location {m.job.location or 'n/a'}; "
        f"salary {m.job.salary or 'not stated'}; "
        f"requires {', '.join(m.job.required_skills) or 'n/a'}; "
        f"reason: {m.match_reason or 'n/a'}; "
        f"top missing skill: {m.top_missing_skill}"
        for m in top
    ) or "- (no matched jobs)"

    prompt = (
        _IMPROVE_PROMPT
        .replace("{profile}", profile.to_prompt_block())
        .replace("{jobs}", jobs_text)
    )
    return chat_model(prompt, ImproveSuggestions, model=MODEL_CHEAP, max_tokens=2000, stage="improve")
