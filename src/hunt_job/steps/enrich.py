"""Stage 3 — fetch verified job pages and extract structured fields with Haiku.

The old research agent had to invent salary / required_skills / challenges from
~160-char Serper snippets. Here the actual posting page is fetched (parallel
GET) and fields are extracted from real page text, several jobs per LLM call.
Links are attached by index in code — the LLM never copies URLs.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import requests

from hunt_job.schemas import EnrichedJobEntry, EnrichedJobList, JobItem
from hunt_job import settings as settings_mod
from hunt_job.steps.search import SearchCandidate
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat_model

FETCH_TIMEOUT = 10
MAX_FETCH_WORKERS = 8
# Moderate cut from 5000 (was 2500 pre-"optimize" commit). Safe to lower now
# that match.py caps match_score for jobs with no extracted skills/company —
# a truncated JD degrades to "correctly filtered as low-confidence" instead
# of "falsely scored as a strong match" (see match.py score_jobs).
PAGE_TEXT_LIMIT = 3500       # chars of page text per job passed to the LLM
JOBS_PER_LLM_CALL = settings_mod.settings.enrich_jobs_per_llm_call

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Page fetch succeeded but content is a soft-block (job may still be open).
_SOFT_BLOCK_MARKERS = (
    "sign in",
    "log in",
    "login",
    "log-in",
    "sign-in",
    "create an account",
    "join now",
    "join to apply",
    "enable javascript",
    "enable cookies",
    "captcha",
    "access denied",
    "unusual traffic",
    "verify you are a human",
    "are you a robot",
    "please enable cookies",
    "subscribe to view",
    "register to continue",
    "đăng nhập",
    "đăng ký",
)

# Clear evidence the posting is closed / not a single job.
_CLOSED_MARKERS = (
    "no longer available",
    "no longer accepting",
    "position has been filled",
    "position filled",
    "job has been closed",
    "this job is closed",
    "posting has expired",
    "job expired",
    "this vacancy is closed",
    "application deadline has passed",
    "không còn tuyển",
    "đã hết hạn",
    "ngừng nhận hồ sơ",
)

_EXTRACT_PROMPT = """\
You are given {n} job postings (search snippet + optional page text). For EACH
posting, extract the fields below. Return ONLY a JSON object — no markdown,
no explanation.

Format:
{
  "jobs": [
    {
      "index": 0,
      "title": "job title",
      "company": "company name",
      "job_category": "short domain label, e.g. 'AI Automation', 'PHP Backend', 'QA Automation'",
      "location": "city / remote",
      "posted_date": "date if stated, else ''",
      "salary": "stated range/amount only, else ''",
      "benefits": "perks mentioned (remote, bonus, insurance) as one string, or ''",
      "required_skills": ["up to 5 must-have skills"],
      "challenges": ["up to 3 difficulties of the role as written"],
      "is_open_posting": true,
      "violates_preferences": false
    }
  ]
}

Rules:
- One entry per posting, using its exact "index".
- Extract ONLY from the provided text — leave a field empty ('' or []) if not stated. NEVER invent data.
- salary: copy the stated range/amount only; use '' if not stated (never invent "Negotiable" or estimates).
- job_category: short domain label (not a full job title), e.g. "AI Automation", "PHP Backend", "QA Automation".
- challenges: up to 3 difficulties of doing the job as written in the posting
  (scope, stack, stakeholders) — not candidate advice.
- required_skills: up to 5 CONCRETE named tools, languages, frameworks, or platforms
  the role requires (e.g. "Python", "n8n", "UiPath", "RPA", "REST API", "AWS", "SQL").
  Look for them in requirements, qualifications, or responsibilities sections.
  Do NOT use generic domain/category words as skills — "AI", "Automation", "Engineering",
  "Technology", "Software", "AI Automation" are NOT skills; they describe the domain
  (that belongs in job_category, not here). If page text is blocked or missing, infer
  from the job title/snippet but extract ONLY the concrete tool/tech names present
  (e.g. title "RPA & AI Automation Engineer" → ["RPA"], NOT ["RPA", "AI", "Automation",
  "Engineering"]). It is better to return fewer entries, or even [], than to pad the
  list with generic words.
- is_open_posting defaults to TRUE. Set false ONLY when the text CLEARLY shows one of:
  (a) expired/closed language ("no longer available", "position filled", "job expired"), OR
  (b) a multi-job search/listing index (many different roles on one page), OR
  (c) not a job posting at all (blog post, company homepage, news article).
- Login walls, paywalls, captcha, empty page text, or partial HTML do NOT mean the job
  is closed. In those cases set is_open_posting=true and extract from the search title
  and snippet.
- violates_preferences: true ONLY when the posting clearly violates these candidate
  preferences (unconfirmed criteria do NOT count as violations):
  {preferences}

Postings:
{postings}

Return JSON only:"""


def fetch_page_text(url: str) -> str:
    """GET the page and reduce HTML to plain text (best-effort, '' on failure)."""
    try:
        resp = requests.get(
            url,
            timeout=FETCH_TIMEOUT,
            allow_redirects=True,
            headers={"User-Agent": _BROWSER_UA},
        )
        if resp.status_code >= 400:
            return ""
        html = resp.text or ""
    except requests.exceptions.RequestException:
        return ""

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
            tag.decompose()
        text = soup.get_text(separator=" ")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)

    return re.sub(r"\s+", " ", text).strip()[:PAGE_TEXT_LIMIT]


def fetch_pages(candidates: list[SearchCandidate]) -> None:
    """Fill candidate.page_text in parallel."""
    if not candidates:
        return
    with ThreadPoolExecutor(max_workers=min(MAX_FETCH_WORKERS, len(candidates))) as pool:
        for candidate, text in zip(candidates, pool.map(lambda c: fetch_page_text(c.url), candidates)):
            candidate.page_text = text


def _contains_any(text: str, markers: tuple[str, ...]) -> bool:
    lower = (text or "").lower()
    return any(m in lower for m in markers)


def is_soft_blocked_page(page_text: str) -> bool:
    """True when fetch returned a login/paywall/captcha page, not real JD body."""
    text = (page_text or "").strip()
    if not text:
        return True
    if len(text) < 80 and _contains_any(text, _SOFT_BLOCK_MARKERS):
        return True
    # Short pages dominated by auth language are soft-blocks.
    if len(text) < 400 and _contains_any(text, _SOFT_BLOCK_MARKERS):
        return True
    # Longer pages that are mostly auth chrome (LinkedIn auth interstitial).
    hits = sum(1 for m in _SOFT_BLOCK_MARKERS if m in text.lower())
    return hits >= 3 and len(text) < 800


def text_says_closed(text: str) -> bool:
    return _contains_any(text, _CLOSED_MARKERS)


def should_keep_as_open(
    entry: EnrichedJobEntry,
    candidate: SearchCandidate,
) -> bool:
    """Decide whether to keep a posting after LLM extraction.

    Login walls / empty fetches must not drop live Serper hits. Only drop when
    there is clear closed/listing evidence in page text or search snippet.
    """
    page = candidate.page_text or ""
    snippet_blob = f"{candidate.title}\n{candidate.snippet}\n{candidate.date}"

    if text_says_closed(page) or text_says_closed(snippet_blob):
        return False

    if entry.is_open_posting is False:
        # LLM often marks login walls as closed — override when evidence is weak.
        if is_soft_blocked_page(page):
            return bool(candidate.title.strip() or entry.title.strip())
        # Real page body and model says not open → trust the model.
        return False

    return True


def _posting_block(idx: int, c: SearchCandidate) -> str:
    parts = [
        f"--- Posting index={idx} ---",
        f"Search result title: {c.title}",
        f"Search snippet: {c.snippet}",
        f"Result date: {c.date or 'unknown'}",
    ]
    if not c.page_text:
        parts.append(
            "Page text: (could not fetch — treat as OPEN unless the snippet "
            "clearly says expired/closed; extract from title + snippet)"
        )
    elif is_soft_blocked_page(c.page_text):
        parts.append(
            "Page text: (login/paywall/blocked — treat as OPEN unless the snippet "
            "clearly says expired/closed; extract from title + snippet only, "
            "leave required_skills/benefits empty rather than guessing)"
        )
    else:
        parts.append(f"Page text: {c.page_text}")
    return "\n".join(parts)


def extract_jobs(
    candidates: list[SearchCandidate],
    preferences: str,
) -> tuple[list[JobItem], list[LLMUsage]]:
    """Batched Haiku extraction. Returns JobItems with links attached in code."""
    jobs: list[JobItem] = []
    usages: list[LLMUsage] = []
    dropped_closed = 0
    dropped_prefs = 0
    kept_soft_block = 0

    for start in range(0, len(candidates), settings_mod.settings.enrich_jobs_per_llm_call):
        batch = candidates[start:start + settings_mod.settings.enrich_jobs_per_llm_call]
        postings = "\n\n".join(_posting_block(i, c) for i, c in enumerate(batch))
        prompt = (
            _EXTRACT_PROMPT
            .replace("{n}", str(len(batch)))
            .replace("{preferences}", preferences or "No specific preferences")
            .replace("{postings}", postings)
        )
        try:
            result, batch_usages = chat_model(
                prompt, EnrichedJobList, model=MODEL_CHEAP, max_tokens=2000, temperature=0.1,
                stage="enrich",
            )
            usages.extend(batch_usages)
        except Exception as exc:
            print(f"[enrich] extraction batch failed, skipping {len(batch)} candidates: {exc}")
            continue

        for entry in result.jobs:
            idx = entry.index
            if not (0 <= idx < len(batch)):
                continue
            candidate = batch[idx]
            if entry.violates_preferences is True:
                dropped_prefs += 1
                print(f"[enrich] drop prefs: {candidate.url[:80]}")
                continue
            if not should_keep_as_open(entry, candidate):
                dropped_closed += 1
                print(
                    f"[enrich] drop closed: {candidate.url[:80]} "
                    f"(llm_open={entry.is_open_posting}, "
                    f"soft_block={is_soft_blocked_page(candidate.page_text or '')})"
                )
                continue
            if entry.is_open_posting is False:
                kept_soft_block += 1
            try:
                jobs.append(JobItem(
                    title=entry.title or candidate.title,
                    company=entry.company,
                    job_category=entry.job_category,
                    salary=entry.salary,
                    benefits=entry.benefits,
                    location=entry.location,
                    posted_date=entry.posted_date or candidate.date,
                    link=candidate.url,                  # exact URL from search — never LLM-copied
                    link_verified=candidate.link_verified,  # False when board blocked the check
                    required_skills=[str(s) for s in entry.required_skills][:5],
                    challenges=[str(s) for s in entry.challenges][:3],
                ))
            except Exception:
                continue

    skills_empty = sum(1 for j in jobs if not j.required_skills)
    print(
        f"[enrich] kept={len(jobs)} dropped_closed={dropped_closed} "
        f"dropped_prefs={dropped_prefs} recovered_soft_block={kept_soft_block} "
        f"empty_skills={skills_empty}"
    )
    for j in jobs:
        print(f"[enrich]   {j.title[:50]!r} skills={j.required_skills}")
    return jobs, usages


def sort_jobs_newest_first(jobs: list[JobItem]) -> list[JobItem]:
    """Sort by posted_date descending; unparseable dates go last."""
    def _key(job: JobItem) -> str:
        if not job.posted_date:
            return "0000"
        try:
            from dateutil import parser as du_parser
            return du_parser.parse(job.posted_date, fuzzy=True).isoformat()
        except Exception:
            return "0000"

    return sorted(jobs, key=_key, reverse=True)
