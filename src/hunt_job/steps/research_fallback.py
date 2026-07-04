"""Gap-filler research agent (the only agent left in the pipeline).

Invoked ONLY when the deterministic query planner + verification yield fewer
verified jobs than requested. A Sonnet agent runs creative searches (different
phrasing, adjacent titles, other boards) and returns candidate URLs; the URLs
then go through the same code-side verify + enrich path as everything else, so
the agent cannot introduce unverified or invented data.
"""
from __future__ import annotations

import os
from typing import List

from pydantic import BaseModel, Field

from hunt_job.schemas import CVProfile
from hunt_job.steps.search import SearchCandidate
from hunt_job.utils.llm_client import MODEL_SMART, LLMUsage

FALLBACK_MAX_ITER = 8


class FallbackCandidate(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""
    date: str = ""


class FallbackCandidates(BaseModel):
    candidates: List[FallbackCandidate] = Field(default_factory=list)


def _build_agent():
    from crewai import LLM, Agent

    from hunt_job.tools.job_tools import search_tool

    llm_kwargs: dict = {
        "model": MODEL_SMART,
        "temperature": 0.4,
        "max_tokens": 4000,
        "api_key": os.getenv("ANTHROPIC_API_KEY"),
        "max_retries": int(os.getenv("ANTHROPIC_MAX_RETRIES", "2")),
    }
    base_url = os.getenv("ANTHROPIC_BASE_URL") or None
    if base_url:
        from hunt_job.utils.proxy_client import ProxyUserAgentInterceptor

        llm_kwargs["base_url"] = base_url
        llm_kwargs["interceptor"] = ProxyUserAgentInterceptor()
        llm_kwargs["max_retries"] = int(os.getenv("ANTHROPIC_MAX_RETRIES", "6"))

    return Agent(
        role="Senior Headhunter",
        goal=(
            "Find additional REAL, currently open job postings matching the "
            "candidate's profile using creative site: searches. Return only "
            "EXACT URLs copied from search results — never invent or modify URLs."
        ),
        backstory=(
            "Senior headhunter expert at finding hard-to-locate openings by "
            "varying job titles, skill keywords, and job boards."
        ),
        tools=[search_tool],
        llm=LLM(**llm_kwargs),
        max_iter=FALLBACK_MAX_ITER,
        allow_delegation=False,
        verbose=True,
    )


def find_more_candidates(
    profile: CVProfile,
    location: str,
    *,
    needed: int,
    exclude_urls: set[str],
    tried_queries: list[str],
) -> tuple[list[SearchCandidate], list[LLMUsage]]:
    """Run the gap-filler agent. Returns ([], []) on any failure — never raises."""
    prompt = (
        f"We need about {needed} MORE job postings near {location} for this candidate:\n"
        f"---\n{profile.to_prompt_block()}\n---\n\n"
        f"These queries were already tried (avoid repeating them):\n"
        + "\n".join(f"  - {q}" for q in tried_queries[:10])
        + "\n\nRun up to 4 NEW site: searches with different angles: alternative job titles, "
        "adjacent roles, different skill keywords, or job boards not yet tried. "
        "Collect the most promising job-posting URLs from the search results. "
        "Copy every URL EXACTLY as returned by the search tool."
    )

    try:
        agent = _build_agent()
        result = agent.kickoff(prompt, response_format=FallbackCandidates)
    except Exception as exc:
        print(f"[research_fallback] agent failed, continuing without it: {exc}")
        return [], []

    usages: list[LLMUsage] = []
    metrics = getattr(result, "usage_metrics", None)
    if metrics is not None:
        usages.append(LLMUsage(
            model=MODEL_SMART,
            prompt_tokens=int(getattr(metrics, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(metrics, "completion_tokens", 0) or 0),
            cached_prompt_tokens=int(getattr(metrics, "cached_prompt_tokens", 0) or 0),
        ))

    parsed = getattr(result, "pydantic", None)
    if not isinstance(parsed, FallbackCandidates):
        return [], usages

    exclude = {u.strip().lower().rstrip("/") for u in exclude_urls}
    candidates = [
        SearchCandidate(
            url=c.url, title=c.title, snippet=c.snippet, date=c.date,
            query="(fallback agent)",
        )
        for c in parsed.candidates
        if c.url and c.url.strip().lower().rstrip("/") not in exclude
    ]
    return candidates, usages
