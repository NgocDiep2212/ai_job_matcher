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

    from hunt_job.tools.job_tools import FALLBACK_SEARCH_TOOLS

    llm_kwargs: dict = {
        "model": MODEL_SMART,
        "temperature": 0.4,
        "max_tokens": 4000,
        "api_key": os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"),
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
            "Find additional REAL, currently open individual job postings matching "
            "the candidate's profile. You MUST call the web_search tool (or job_search) "
            "with creative site: queries — do not answer without using the tool. "
            "Return only EXACT URLs copied from tool results — never invent or modify URLs. "
            "Prefer fewer real postings over padding with listing or login pages."
        ),
        backstory=(
            "Senior headhunter expert at finding hard-to-locate openings by "
            "varying job titles, skill keywords, and job boards. Always uses the "
            "web_search tool to run Google queries."
        ),
        tools=list(FALLBACK_SEARCH_TOOLS),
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
    preferences: str = "",
) -> tuple[list[SearchCandidate], list[LLMUsage]]:
    """Run the gap-filler agent. Returns ([], []) on any failure — never raises."""
    exclude_list = sorted(u for u in exclude_urls if u)[:30]
    exclude_block = (
        "\n".join(f"  - {u}" for u in exclude_list)
        if exclude_list
        else "  (none)"
    )
    prefs = preferences.strip() or "No specific preferences"

    prompt = (
        f"Find up to {needed} MORE individual job postings near {location} "
        f"for this candidate (prefer fewer real postings over padding):\n"
        f"---\n{profile.to_prompt_block()}\n---\n\n"
        f"Candidate preferences (avoid clear violations):\n{prefs}\n\n"
        f"These queries were already tried (avoid repeating them):\n"
        + "\n".join(f"  - {q}" for q in tried_queries[:10])
        + "\n\nDo not return any of these URLs (already collected):\n"
        + exclude_block
        + "\n\nYou MUST use the web_search tool (alias: job_search) — call it up to 4 times "
        "with NEW site: queries (alternative titles, adjacent roles, different skill keywords, "
        "or boards not yet tried). Do not claim the tool is unavailable. "
        "Collect only individual job-posting URLs from the tool output (not search-result lists "
        "or expired notices). "
        "Copy every URL, title, snippet, and date EXACTLY as returned by web_search — "
        "never invent or modify them."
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
            stage="fallback",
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
    return candidates[: max(0, needed)], usages
