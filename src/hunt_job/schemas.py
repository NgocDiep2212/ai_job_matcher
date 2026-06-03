from typing import List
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
    """Wrapper so the researcher returns a strict, parseable structure."""

    jobs: List[JobItem] = Field(default_factory=list)


class RewrittenBullet(BaseModel):
    original: str
    improved: str


class ImproveSuggestions(BaseModel):
    rewritten_bullets: List[RewrittenBullet] = Field(default_factory=list)
    missing_skills: List[str] = Field(default_factory=list)
    keywords_to_add: List[str] = Field(default_factory=list)
    quick_wins: List[str] = Field(default_factory=list)
