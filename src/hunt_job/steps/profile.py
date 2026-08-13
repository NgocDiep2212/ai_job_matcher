"""Stage 1 — unified CV profile extraction.

One cheap LLM call replaces the old two-step flow (rule/LLM skills extraction
in before_kickoff + a separate cv_analyzer agent task): skills matrix, domain,
experience level, target title groups, strengths and gaps all come back in a
single validated JSON object, cached per CV hash + prompt version.
"""
from __future__ import annotations

from hunt_job.schemas import CVProfile
from hunt_job.utils.cv_cache import get_cv_hash, load_cache, save_cache
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

PROFILE_PROMPT_VERSION = "v4"

_PROFILE_PROMPT = """\
Analyze this CV and return ONLY a JSON object — no markdown, no explanation.

Format:
{
  "domain": "the candidate's professional domain, e.g. 'AI Automation Engineering', 'Digital Marketing', 'Finance'",
  "experience_level": "junior | mid | senior | lead",
  "years_experience": "e.g. '4 years'",
  "title_groups": ["2-4 job title groups this candidate should target, derived from THIS CV"],
  "skills": {"Category Name": ["skill1", "skill2"]},
  "experience_summary": ["at most 5 bullet points summarizing experience"],
  "strengths": ["at most 4 items"],
  "gaps": ["at most 4 items"]
}

Rules:
- experience_level: exactly one of: junior | mid | senior | lead
- Use natural skill category names matching the candidate's domain (at most 8 categories, 10 skills each)
- List only skills the candidate demonstrably has — never invent skills
- Normalize aliases: "React.js" -> "React", "node" -> "Node.js", "Postgres" -> "PostgreSQL"
- Exclude vague entries like "fast learner", "team player"
- Derive title_groups from the candidate's actual skills and seniority — never a preset list
- title_groups[0] MUST be the primary target title (closest to their current role / headline)
- Secondary titles must be close lateral moves, not broad umbrellas. Prefer specific titles
  (e.g. "AI Automation Engineer", "Integration Engineer", "LLM Application Engineer") over
  generic ones ("Backend Developer", "Full Stack Developer", "Software Engineer") unless that
  generic title is clearly their primary identity on the CV
- title_groups must be ATS-friendly market titles: do NOT embed specializations in parentheses
  or ampersand clauses. Prefer separate titles ("AI Engineer", "RAG Engineer") over
  "AI Engineer (Chatbot & RAG)". Keep each title short (typically 2–4 words).
- Do NOT list a title the candidate cannot realistically apply for at their level (e.g. Principal
  for a junior)
- strengths: outcomes or differentiators evidenced in the CV (metrics, ownership, domain depth)
  — do not repeat the skills list
- gaps: skills or experience the candidate lacks for title_groups[0] specifically (not generic
  soft skills). Prefer 2–4 concrete, learnable items

CV:
{cv_text}

Return JSON only:"""


def build_profile(cv_text: str) -> tuple[CVProfile, list[LLMUsage]]:
    """Return the CV profile, from cache when possible. Raises on LLM failure."""
    cv_hash = get_cv_hash(cv_text)

    cached = load_cache("profile", cv_hash, version=PROFILE_PROMPT_VERSION)
    if cached is not None:
        return CVProfile.model_validate(cached), []

    prompt = _PROFILE_PROMPT.replace("{cv_text}", cv_text[:8000])
    # chat_model (not chat + manual parse): gives profile the same one-shot
    # JSON-repair retry that enrich/score/improve already have, so a
    # malformed response (the proxy doesn't reliably honor max_tokens — see
    # llm_client diagnostics) degrades to one retry instead of crashing the
    # whole pipeline after the CV has already been billed.
    profile, usages = chat_model(
        prompt, CVProfile, model=MODEL_CHEAP, max_tokens=1500, temperature=0.1, stage="profile",
    )

    save_cache("profile", cv_hash, profile.model_dump(), version=PROFILE_PROMPT_VERSION)
    return profile, usages
