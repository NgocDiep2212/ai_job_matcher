"""Stage 5 — CV improvement suggestions + report prose (one Haiku call).

Also produces the two prose sections the report template cannot derive from
data (executive summary and action plan), so no separate reporter LLM is needed.
"""
from __future__ import annotations

from hunt_job.schemas import CVProfile, ImproveSuggestions, MatchedJob
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

TOP_JOBS_FOR_IMPROVEMENT = 5

_IMPROVE_PROMPT = """\
The candidate below is targeting the listed top-matched jobs. Suggest targeted
CV improvements and short report prose. Return ONLY a JSON object.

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
- rewritten_bullets: rewrite real bullets from the candidate's experience summary
  to better target the top jobs — never invent experience.
- missing_skills / keywords_to_add: derived from the top jobs' requirements.
- action_plan: at most 5 concrete application steps.

Return JSON only:"""


def suggest_improvements(
    profile: CVProfile,
    matched: list[MatchedJob],
) -> tuple[ImproveSuggestions, list[LLMUsage]]:
    top = matched[:TOP_JOBS_FOR_IMPROVEMENT]
    jobs_text = "\n".join(
        f"- {m.job.title} at {m.job.company} (match {m.match_score}%): "
        f"requires {', '.join(m.job.required_skills) or 'n/a'}; "
        f"top missing skill: {m.top_missing_skill}"
        for m in top
    ) or "- (no matched jobs)"

    prompt = (
        _IMPROVE_PROMPT
        .replace("{profile}", profile.to_prompt_block())
        .replace("{jobs}", jobs_text)
    )
    return chat_model(prompt, ImproveSuggestions, model=MODEL_CHEAP, max_tokens=2000)
