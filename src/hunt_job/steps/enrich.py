"""Stage 3 — fetch verified job pages and extract structured fields with Haiku.

The old research agent had to invent salary / required_skills / challenges from
~160-char Serper snippets. Here the actual posting page is fetched (parallel
GET) and fields are extracted from real page text, several jobs per LLM call.
Links are attached by index in code — the LLM never copies URLs.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

import requests

from hunt_job.schemas import JobItem
from hunt_job.steps.search import SearchCandidate
from hunt_job.utils.json_parse import extract_json_object
from hunt_job.utils.llm_client import MODEL_CHEAP, LLMUsage, chat

FETCH_TIMEOUT = 10
MAX_FETCH_WORKERS = 8
PAGE_TEXT_LIMIT = 2500       # chars of page text per job passed to the LLM
JOBS_PER_LLM_CALL = 4

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_EXTRACT_PROMPT = """\
You are given {n} job postings (search snippet + page text). For EACH posting,
extract the fields below. Return ONLY a JSON object — no markdown, no explanation.

Format:
{
  "jobs": [
    {
      "index": 0,
      "title": "job title",
      "company": "company name",
      "job_category": "role category reflecting the actual domain",
      "location": "city / remote",
      "posted_date": "date if stated, else ''",
      "salary": "stated range or 'Negotiable'",
      "benefits": "perks mentioned (remote, bonus, insurance) as one string, or ''",
      "required_skills": ["up to 5 must-have skills"],
      "challenges": ["up to 3 main role challenges"],
      "is_open_posting": true,
      "violates_preferences": false
    }
  ]
}

Rules:
- One entry per posting, using its exact "index".
- Extract ONLY from the provided text — leave a field empty ('' or []) if not stated. NEVER invent data.
- is_open_posting: false when the text clearly shows the page is a listing index,
  a login wall, an expired/closed posting, or not a job posting at all.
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


def _posting_block(idx: int, c: SearchCandidate) -> str:
    parts = [
        f"--- Posting index={idx} ---",
        f"Search result title: {c.title}",
        f"Search snippet: {c.snippet}",
        f"Result date: {c.date or 'unknown'}",
    ]
    if c.page_text:
        parts.append(f"Page text: {c.page_text}")
    else:
        parts.append("Page text: (could not fetch — use the snippet only)")
    return "\n".join(parts)


def extract_jobs(
    candidates: list[SearchCandidate],
    preferences: str,
) -> tuple[list[JobItem], list[LLMUsage]]:
    """Batched Haiku extraction. Returns JobItems with links attached in code."""
    jobs: list[JobItem] = []
    usages: list[LLMUsage] = []

    for start in range(0, len(candidates), JOBS_PER_LLM_CALL):
        batch = candidates[start:start + JOBS_PER_LLM_CALL]
        postings = "\n\n".join(_posting_block(i, c) for i, c in enumerate(batch))
        prompt = (
            _EXTRACT_PROMPT
            .replace("{n}", str(len(batch)))
            .replace("{preferences}", preferences or "No specific preferences")
            .replace("{postings}", postings)
        )
        try:
            text, usage = chat(prompt, model=MODEL_CHEAP, max_tokens=2000, temperature=0.1)
            usages.append(usage)
            data = extract_json_object(text)
        except Exception as exc:
            print(f"[enrich] extraction batch failed, skipping {len(batch)} candidates: {exc}")
            continue

        for entry in data.get("jobs", []):
            try:
                idx = int(entry.get("index", -1))
            except (TypeError, ValueError):
                continue
            if not (0 <= idx < len(batch)):
                continue
            if entry.get("is_open_posting") is False:
                continue
            if entry.get("violates_preferences") is True:
                continue
            candidate = batch[idx]
            try:
                jobs.append(JobItem(
                    title=str(entry.get("title", "") or candidate.title),
                    company=str(entry.get("company", "")),
                    job_category=str(entry.get("job_category", "")),
                    salary=str(entry.get("salary", "")),
                    benefits=str(entry.get("benefits", "")),
                    location=str(entry.get("location", "")),
                    posted_date=str(entry.get("posted_date", "") or candidate.date),
                    link=candidate.url,                  # exact URL from search — never LLM-copied
                    link_verified=candidate.link_verified,  # False when board blocked the check
                    required_skills=[str(s) for s in entry.get("required_skills", [])][:5],
                    challenges=[str(s) for s in entry.get("challenges", [])][:3],
                ))
            except Exception:
                continue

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
