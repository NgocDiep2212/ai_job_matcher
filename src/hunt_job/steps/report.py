"""Stage 6 — deterministic markdown report (Jinja2, zero LLM calls).

Replaces the final_reporter agent: every table is rendered from validated
Pydantic objects, so apply links are byte-exact and nothing can be invented.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from jinja2 import Template

from hunt_job.schemas import CVProfile, ImproveSuggestions, MatchedJob

_TEMPLATE = Template("""\
# Job Match Report

## Executive Summary
{{ summary }}

## Top Matching Jobs

| Rank | Job Title | Company | Category | Match% | Prob% | Salary | Benefits | Apply Link | Status |
|---|---|---|---|---|---|---|---|---|---|
{% for m in matched -%}
| {{ loop.index }} | {{ m.job.title | e }} | {{ (m.job.company or "—") | e }} | {{ m.job.job_category | e }} | {{ m.match_score }} | {{ m.apply_probability }} | {{ m.job.salary or "—" }} | {{ m.job.benefits or "—" }} | [Apply ↗]({{ m.job.link }}) | {{ "✅ Verified" if m.job.link_verified else "⚠️ Unverified" }} |
{% endfor %}

## Match Details

| Job Title | Match Reason | Top Missing Skill |
|---|---|---|
{% for m in matched -%}
| {{ m.job.title | e }} | {{ m.match_reason | e }} | {{ m.top_missing_skill | e }} |
{% endfor %}

## Most Required Skills

| Skill | Frequency | Candidate Has? |
|---|---|---|
{% for skill, count, has in skill_rows -%}
| {{ skill | e }} | {{ count }} | {{ "✅" if has else "❌" }} |
{% endfor %}

## Key Challenges by Job Category
{% if challenges_by_category %}
{% for category, challenges in challenges_by_category %}
**{{ category }}**
{% for c in challenges -%}
- {{ c }}
{% endfor %}
{% endfor %}
{% else %}
_No challenge details extracted (pages were limited or blocked)._
{% endif %}

## CV Improvement Highlights
{% for b in improvements.rewritten_bullets -%}
- **Before:** {{ b.original }}
  **After:** {{ b.improved }}
{% endfor -%}
{% for w in improvements.quick_wins -%}
- {{ w }}
{% endfor %}
{% if improvements.missing_skills %}
**Skills to add:** {{ improvements.missing_skills | join(", ") }}
{% endif -%}
{% if improvements.keywords_to_add %}
**ATS keywords:** {{ improvements.keywords_to_add | join(", ") }}
{% endif %}

## Apply Action Plan
{% for step in action_plan -%}
{{ loop.index }}. {{ step }}
{% endfor %}

## Notes & Warnings
{% for note in notes -%}
- {{ note }}
{% endfor %}
""")


def _skill_frequency_rows(
    matched: list[MatchedJob],
) -> list[tuple[str, int, bool]]:
    """Aggregate required-skill frequency across matched jobs.

    "Candidate Has?" reuses the per-job `matched_skills` already judged by the
    match-scoring LLM (same semantic judgment that produces skill_overlap /
    top_missing_skill) instead of re-guessing with string matching in code —
    this keeps the report internally consistent and avoids maintaining a
    hand-written skill-alias table that can never cover every domain.
    """
    counter: Counter[str] = Counter()
    canonical: dict[str, str] = {}
    has_flags: dict[str, bool] = {}
    for m in matched:
        matched_lower = {s.strip().lower() for s in m.matched_skills}
        for skill in m.job.required_skills:
            key = skill.strip().lower()
            if not key:
                continue
            counter[key] += 1
            canonical.setdefault(key, skill.strip())
            if key in matched_lower:
                has_flags[key] = True
            else:
                has_flags.setdefault(key, False)

    rows = []
    for key, count in counter.most_common(15):
        rows.append((canonical[key], count, has_flags.get(key, False)))
    return rows


def _challenges_by_category(matched: list[MatchedJob]) -> list[tuple[str, list[str]]]:
    grouped: dict[str, list[str]] = {}
    for m in matched:
        category = m.job.job_category or "Other"
        bucket = grouped.setdefault(category, [])
        for c in m.job.challenges:
            if c and c not in bucket:
                bucket.append(c)
    return [(cat, challenges) for cat, challenges in grouped.items() if challenges]


def build_report(
    matched: list[MatchedJob],
    profile: CVProfile,
    improvements: ImproveSuggestions,
    *,
    job_preferences: str = "",
    unverified_note: str = "",
) -> str:
    notes = [
        "Links were verified automatically at generation time — check manually before applying.",
    ]
    if job_preferences and job_preferences != "No specific preferences":
        notes.append(
            f"Preferences ({job_preferences}) were checked against posting text where possible; "
            "criteria not stated in a posting could not be verified."
        )
    if unverified_note:
        notes.append(unverified_note)

    action_plan = improvements.action_plan[:5] or [
        "Apply to the top 3 matched jobs this week.",
        "Update your CV with the suggested keywords first.",
    ]

    return _TEMPLATE.render(
        summary=improvements.executive_summary
        or f"Candidate profile: {profile.domain}, {profile.experience_level}.",
        matched=matched,
        skill_rows=_skill_frequency_rows(matched),
        challenges_by_category=_challenges_by_category(matched),
        improvements=improvements,
        action_plan=action_plan,
        notes=notes[:3],
    )


def save_report(report_md: str, path: str = "outputs/report.md") -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report_md, encoding="utf-8")
    return out
