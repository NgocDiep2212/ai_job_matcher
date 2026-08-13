"""Stage 2 — deterministic query planning + parallel Serper searches + dedup.

The old flow delegated query planning to a Sonnet agent (one LLM round trip per
search + per link check). Query construction is largely deterministic
(title group x platform x location), so it is done in code and all searches run
in parallel. Results are deduped by URL and against the cross-run jobs store.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import requests

from hunt_job.schemas import CVProfile
from hunt_job import settings as settings_mod
from hunt_job.utils import jobs_store

SEARCH_TIMEOUT = 10

# Back-compat aliases (resolved at import; call sites should prefer settings_mod.settings)
MAX_QUERIES = settings_mod.settings.max_queries
RESULTS_PER_QUERY = settings_mod.settings.results_per_query

# General platforms per region (mirrors the old research_task instructions)
_REGION_PLATFORMS: dict[str, list[str]] = {
    "vietnam": [
        "linkedin.com/jobs", "vietnamworks.com", "topcv.vn",
        "glints.com", "careerbuilder.vn",
    ],
    "singapore": [
        "linkedin.com/jobs", "jobstreet.com", "glints.com",
        "mycareersfuture.gov.sg", "indeed.com",
    ],
    "sea": ["linkedin.com/jobs", "jobstreet.com", "glints.com", "indeed.com"],
    "australia": ["seek.com.au", "linkedin.com/jobs", "indeed.com.au"],
    "global": ["linkedin.com/jobs", "indeed.com", "glassdoor.com", "remote.co"],
}

# Domain-specific additions
_DOMAIN_PLATFORMS: dict[str, list[str]] = {
    "tech": ["itviec.com", "topdev.vn", "wellfound.com"],
    "design": ["dribbble.com/jobs", "behance.net/joblist"],
    "finance": ["cfajobs.com", "accounting.com/jobs"],
    "marketing": ["marketinghire.com"],
    "healthcare": ["healthcarejobsite.com"],
}

# These boards index Vietnamese/regional jobs and respond poorly to long English
# quoted titles like "LLM Application Engineer". Use short unquoted keywords instead.
_KEYWORD_MODE_PLATFORMS: frozenset[str] = frozenset({"itviec.com", "topdev.vn"})

_TECH_HINTS = (
    "software", "engineer", "developer", "data", "ai", "machine learning",
    "devops", "qa", "it ", "information technology", "backend", "frontend",
)
_DOMAIN_HINTS = {
    "design": ("design", "ux", "ui", "graphic"),
    "finance": ("finance", "account", "audit", "banking", "risk"),
    "marketing": ("marketing", "seo", "brand", "growth", "content"),
    "healthcare": ("health", "medical", "nurse", "pharma", "clinic"),
}


# URL fragments that identify listing/search/tag index pages rather than a
# single job posting — dropped before verification to save HTTP + LLM work.
_LISTING_URL_HINTS: tuple[str, ...] = (
    "/jobs/search",          # linkedin search results
    "click_source=",         # itviec skill-tag pages
    "source=search_job",     # itviec paginated search
    "?page=", "&page=",      # paginated indexes
    "/tim-viec-lam-",        # topcv category listings
    "/it-jobs?",             # itviec filtered listing
)


def _looks_like_listing_page(url: str) -> bool:
    low = url.lower()
    return any(hint in low for hint in _LISTING_URL_HINTS)


@dataclass
class SearchCandidate:
    """One organic search result — a potential job posting."""

    url: str
    title: str = ""
    snippet: str = ""
    date: str = ""
    query: str = ""
    seen_before: bool = False   # already recorded alive in a previous run
    page_text: str = ""         # filled by the enrich step
    link_verified: bool = True  # False when the board blocked verification (403/999/…)
    relevance_score: int = 0    # set by rank_by_title_relevance; kept for trace/debug


@dataclass
class SearchOutcome:
    candidates: list[SearchCandidate] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _detect_region(location: str) -> str:
    loc = location.lower()
    if any(k in loc for k in ("vietnam", "viet nam", "hanoi", "ha noi",
                              "ho chi minh", "hcmc", "saigon", "da nang")):
        return "vietnam"
    if "singapore" in loc:
        return "singapore"
    if any(k in loc for k in ("malaysia", "indonesia", "philippines", "thailand")):
        return "sea"
    if any(k in loc for k in ("australia", "sydney", "melbourne", "new zealand", "auckland")):
        return "australia"
    return "global"


def _detect_domain_key(profile: CVProfile) -> str | None:
    text = " ".join([profile.domain, *profile.title_groups]).lower()
    if any(h in text for h in _TECH_HINTS):
        return "tech"
    for key, hints in _DOMAIN_HINTS.items():
        if any(h in text for h in hints):
            return key
    return None


def _title_keywords(title: str) -> str:
    """Return 2–3 core searchable words from a title, dropping generic suffixes.

    "AI Automation Engineer" → "AI Automation"
    "LLM Application Engineer" → "LLM Application"
    "Workflow Automation Developer" → "Workflow Automation"
    """
    stop = {
        "engineer", "developer", "specialist", "manager", "lead", "senior",
        "junior", "fresher", "intern", "officer", "executive", "staff",
    }
    words = [
        w for w in title.replace("/", " ").replace("-", " ").split()
        if w.lower() not in stop and len(w) > 1
    ]
    return " ".join(words[:3])


def _searchable_title(title: str) -> str:
    """Strip parentheticals and ampersands so Serper can match real board titles.

    "AI Engineer (Chatbot & RAG)" → "AI Engineer"
    """
    cleaned = re.sub(r"\([^)]*\)", " ", title or "")
    cleaned = cleaned.replace("&", " ")
    return " ".join(cleaned.split())


def _needs_keyword_mode(title: str) -> bool:
    """True when an exact quoted title is unlikely to hit job-board indexes."""
    if "(" in (title or "") or "&" in (title or ""):
        return True
    words = (title or "").replace("/", " ").replace("-", " ").split()
    return len(words) > 4


def _next_title(titles: list[str], slot: int) -> str:
    """Limit-independent title stream: primary, primary, secondary, repeat.

    Primary title (index 0) always gets ~2/3 of slots so broad secondary titles
    like "Backend Developer" cannot dominate search. Pattern is stable across
    limit values so plan_queries(n) is always a prefix of plan_queries(m>n).
    """
    if not titles:
        return "professional"
    if len(titles) == 1:
        return titles[0]
    # slots 0,1 -> primary; slot 2 -> secondary[0]; slots 3,4 -> primary; ...
    if slot % 3 != 2:
        return titles[0]
    secondary = titles[1:]
    return secondary[(slot // 3) % len(secondary)]


def plan_queries(
    profile: CVProfile, location: str, limit: int | None = None
) -> list[str]:
    """Build up to `limit` site: queries — primary title prioritized across platforms.

    Default limit is ``settings.max_queries`` (HJ_MAX_QUERIES).
    """
    if limit is None:
        limit = settings_mod.settings.max_queries
    region = _detect_region(location)
    platforms = list(_REGION_PLATFORMS[region])

    domain_key = _detect_domain_key(profile)
    if domain_key:
        platforms.extend(_DOMAIN_PLATFORMS[domain_key])

    titles = profile.title_groups or [profile.domain or "professional"]
    loc_token = "" if _detect_region(location) == "global" and "remote" in location.lower() else location

    # Walk (platform, prioritized-title) pairs; when a query would duplicate,
    # add a skill keyword so later-round queries stay distinct.
    skills = profile.skills_flat()[:4]
    queries: list[str] = []
    i = 0
    max_attempts = len(platforms) * max(len(titles), 1) * (1 + len(skills)) * 2
    while len(queries) < limit and i < max_attempts:
        platform = platforms[i % len(platforms)]
        title = _next_title(titles, len(queries))
        clean = _searchable_title(title) or title
        # Keyword mode: itviec/topdev always, plus any title with (), &, or >4 words
        # (exact quoted niche titles rarely exist on boards).
        use_kw = platform in _KEYWORD_MODE_PLATFORMS or _needs_keyword_mode(title)
        if use_kw:
            kw = _title_keywords(clean)
            q = f"site:{platform} {kw} {loc_token}".strip()
        else:
            q = f'site:{platform} {clean} {loc_token}'.strip()
        if q in queries and skills:
            skill = skills[(i // len(platforms)) % len(skills)]
            if use_kw:
                q = f"site:{platform} {_title_keywords(clean)} {skill} {loc_token}".strip()
            else:
                q = f'site:{platform} "{clean}" {skill} {loc_token}'.strip()
        if q not in queries:
            queries.append(q)
        i += 1
    return queries



def title_relevance(text: str, profile: CVProfile) -> int:
    """Score how well a job title/snippet matches the candidate's target titles.

    Primary title_groups weigh more.
    Over-senior roles penalized for juniors; under-level roles (intern/fresher)
    penalized for candidates who already have experience.
    """
    hay = (text or "").lower()
    if not hay:
        return 0

    score = 0
    for i, group in enumerate(profile.title_groups or [profile.domain]):
        weight = max(1, 4 - i)
        phrase = (group or "").lower().strip()
        if not phrase:
            continue
        if phrase in hay:
            score += weight * 4
        tokens = [t for t in phrase.replace("/", " ").replace("-", " ").split() if len(t) > 2]
        score += weight * sum(1 for t in tokens if t in hay)

    level = (profile.experience_level or "").lower()

    # Over-senior penalty: junior/entry/intern candidates should not chase lead/principal roles
    if level in ("junior", "entry", "intern"):
        if any(w in hay for w in ("principal", "staff ", "staff-", "director", "head of", "vp ")):
            score -= 6
        elif "senior" in hay or "lead" in hay:
            score -= 2

    # Under-level penalty: candidates with real experience should not be ranked
    # alongside intern/fresher postings ahead of mid-level roles.
    if level in ("junior", "mid", "senior", "lead"):
        if any(w in hay for w in ("intern", "fresher", "trainee", "apprentice")):
            score -= 5

    return score


def rank_by_title_relevance(
    candidates: list[SearchCandidate], profile: CVProfile
) -> list[SearchCandidate]:
    """Prefer postings whose title/snippet align with primary target titles."""
    for c in candidates:
        c.relevance_score = title_relevance(f"{c.title} {c.snippet}", profile)
    return sorted(candidates, key=lambda c: c.relevance_score, reverse=True)


def _serper_search(query: str) -> tuple[list[SearchCandidate], str | None]:
    """One Serper call. Returns (candidates, error_message)."""
    api_key = os.getenv("SERPER_API_KEY", "")
    if not api_key:
        return [], "SERPER_API_KEY is not set"
    try:
        resp = requests.post(
            "https://google.serper.dev/search",
            json={"q": query, "num": settings_mod.settings.results_per_query, "tbs": "qdr:m"},
            headers={
                "X-API-KEY": api_key,
                "Content-Type": "application/json",
            },
            timeout=SEARCH_TIMEOUT,
        )
        resp.raise_for_status()
    except requests.exceptions.RequestException as exc:
        return [], f"{query!r}: {exc}"

    candidates = [
        SearchCandidate(
            url=r.get("link", ""),
            title=r.get("title", ""),
            snippet=r.get("snippet", ""),
            date=r.get("date", ""),
            query=query,
        )
        for r in resp.json().get("organic", [])
        if r.get("link")
    ]
    return candidates, None


def run_searches(queries: list[str]) -> SearchOutcome:
    """Run all queries in parallel, dedup by URL, flag cross-run duplicates."""
    outcome = SearchOutcome(queries=queries)

    with ThreadPoolExecutor(max_workers=min(6, len(queries) or 1)) as pool:
        for candidates, error in pool.map(_serper_search, queries):
            if error:
                outcome.errors.append(error)
            outcome.candidates.extend(candidates)

    by_url: dict[str, SearchCandidate] = {}
    for c in outcome.candidates:
        if _looks_like_listing_page(c.url):
            continue
        key = c.url.strip().lower().rstrip("/")
        if key not in by_url:
            by_url[key] = c
    outcome.candidates = list(by_url.values())

    try:
        seen = jobs_store.seen_urls([c.url for c in outcome.candidates])
        for c in outcome.candidates:
            c.seen_before = c.url in seen
    except Exception:
        pass

    return outcome
