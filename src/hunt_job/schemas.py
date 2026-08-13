from typing import Dict, List

from pydantic import BaseModel, Field


class JobItem(BaseModel):
    title: str
    company: str
    job_category: str = ""          # e.g. "PHP Backend", "QA Automation", "AI Engineer"
    salary: str = ""                # salary range, e.g. "$800–1500"
    benefits: str = ""              # brief benefits: bonus, remote, insurance, etc.
    location: str = ""
    posted_date: str = ""
    link: str = ""
    link_verified: bool = False
    required_skills: List[str] = Field(default_factory=list)   # must-have skills (≤5)
    challenges: List[str] = Field(default_factory=list)         # main challenges of role (≤3)


class JobList(BaseModel):
    """Wrapper so job extraction returns a strict, parseable structure."""

    jobs: List[JobItem] = Field(default_factory=list)


class EnrichedJobEntry(BaseModel):
    """LLM extraction row for one posting; link is attached in code by index."""

    index: int
    title: str = ""
    company: str = ""
    job_category: str = ""
    location: str = ""
    posted_date: str = ""
    salary: str = ""
    benefits: str = ""
    required_skills: List[str] = Field(default_factory=list)
    challenges: List[str] = Field(default_factory=list)
    is_open_posting: bool = True
    violates_preferences: bool = False


class EnrichedJobList(BaseModel):
    jobs: List[EnrichedJobEntry] = Field(default_factory=list)


class CVProfile(BaseModel):
    """Unified CV analysis — produced by one cheap LLM call, cached per CV hash."""

    domain: str = ""                                   # e.g. "Software Engineering", "Marketing"
    experience_level: str = ""                         # junior / mid / senior / lead
    years_experience: str = ""
    title_groups: List[str] = Field(default_factory=list)      # target job title groups
    skills: Dict[str, List[str]] = Field(default_factory=dict)  # {category: [skills]}
    experience_summary: List[str] = Field(default_factory=list)  # ≤5 bullets
    strengths: List[str] = Field(default_factory=list)  # ≤4 items
    gaps: List[str] = Field(default_factory=list)       # ≤4 items

    def skills_flat(self) -> List[str]:
        return [s for group in self.skills.values() for s in group]

    def skills_markdown(self) -> str:
        return "\n".join(
            f"- **{cat}**: {', '.join(items)}" for cat, items in self.skills.items()
        )

    def to_prompt_block(self) -> str:
        """Compact plain-text profile for LLM prompts."""
        lines = [
            f"Domain: {self.domain}",
            f"Experience level: {self.experience_level} ({self.years_experience})",
            f"Target title groups: {', '.join(self.title_groups)}",
            "Skills:",
        ]
        lines += [f"  {cat}: {', '.join(items)}" for cat, items in self.skills.items()]
        if self.experience_summary:
            lines.append("Experience summary:")
            lines += [f"  - {b}" for b in self.experience_summary]
        if self.strengths:
            lines.append(f"Strengths: {'; '.join(self.strengths)}")
        if self.gaps:
            lines.append(f"Gaps: {'; '.join(self.gaps)}")
        return "\n".join(lines)


class JobScore(BaseModel):
    """Per-job sub-scores emitted by the LLM; final math is computed in code."""

    index: int
    skill_overlap: int = 0            # 0–100
    role_fit: int = 0                 # 0–100
    preference_alignment: int = 0     # 0–100
    salary_above_expectation: bool = False
    hard_skill_gaps: int = 0          # required skills completely absent from CV
    soft_mismatches: int = 0          # wrong seniority / work mode
    match_reason: str = ""
    top_missing_skill: str = "None"
    matched_skills: List[str] = Field(default_factory=list)  # subset of required_skills the candidate has


class JobScoreList(BaseModel):
    scores: List[JobScore] = Field(default_factory=list)


class MatchedJob(BaseModel):
    """Job + computed scores — the unit rendered in the final report."""

    job: JobItem
    match_score: int = 0
    apply_probability: int = 0
    match_reason: str = ""
    top_missing_skill: str = "None"
    matched_skills: List[str] = Field(default_factory=list)  # subset of job.required_skills the candidate has
    # Raw LLM sub-scores, carried through from JobScore for trace/eval inspection —
    # report.py never renders these; compute_match already folded them into
    # match_score/apply_probability. Kept here so a trace dump or a ranking eval
    # can see *why* a job scored the way it did without re-plumbing a second
    # return value through score_jobs' callers.
    skill_overlap: int = 0
    role_fit: int = 0
    preference_alignment: int = 0
    hard_skill_gaps: int = 0
    soft_mismatches: int = 0


class RewrittenBullet(BaseModel):
    original: str
    improved: str


class ImproveSuggestions(BaseModel):
    rewritten_bullets: List[RewrittenBullet] = Field(default_factory=list)
    missing_skills: List[str] = Field(default_factory=list)
    keywords_to_add: List[str] = Field(default_factory=list)
    quick_wins: List[str] = Field(default_factory=list)
    executive_summary: str = ""
    action_plan: List[str] = Field(default_factory=list)
