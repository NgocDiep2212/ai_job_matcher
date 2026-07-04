"""Batch link verification in code — no LLM round trips.

Replaces the old JobLinkCheckerTool agent tool: every URL check used to cost a
full Sonnet iteration (with the entire conversation history as input). Here all
URLs are verified in parallel with plain HTTP requests, and known-dead URLs
from previous runs are skipped via the jobs store.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

from hunt_job.utils import jobs_store

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)

# Registrable domains of job boards we consider trustworthy. Checked against
# the parsed hostname (exact or subdomain suffix) — NOT a substring match, so
# "linkedin.com.evil.xyz" does not pass.
TRUSTED_DOMAINS: frozenset[str] = frozenset({
    # Vietnam
    "itviec.com",
    "vietnamworks.com",
    "topcv.vn",
    "topdev.vn",
    "careerbuilder.vn",
    "mywork.com.vn",
    "careerviet.vn",
    # SEA / global
    "linkedin.com",
    "jobstreet.com",
    "glints.com",
    "mycareersfuture.gov.sg",
    "indeed.com",
    "indeed.com.au",
    "seek.com.au",
    "glassdoor.com",
    "remote.co",
    "wellfound.com",
    # Domain-specific boards referenced by the query planner
    "dribbble.com",
    "behance.net",
    "cfajobs.com",
    "accounting.com",
    "marketinghire.com",
    "healthcarejobsite.com",
    "careers.google.com",
})

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

VERIFY_TIMEOUT = 8
MAX_WORKERS = 8


def is_trusted_domain(url: str) -> bool:
    """True when the URL's hostname is a trusted job-board domain or a subdomain of one."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in TRUSTED_DOMAINS)


# Statuses that mean "the board blocked our request", NOT "the job is gone".
# TopCV/JobsGo answer 403 (Cloudflare), LinkedIn uses 999 or refuses connections.
_BLOCKED_STATUSES = frozenset({401, 403, 405, 406, 429, 999})
# Only these statuses prove the posting no longer exists.
_DEAD_STATUSES = frozenset({404, 410})


@dataclass
class LinkStatus:
    url: str
    valid: bool            # confirmed reachable (2xx/3xx)
    status_code: int
    trusted: bool
    message: str = ""
    blocked: bool = False  # anti-bot / network block — job may well be alive
    dead: bool = False     # confirmed gone (404/410) — safe to cache as dead


def check_link(url: str) -> LinkStatus:
    """Classify one URL: valid (2xx/3xx), dead (404/410), or blocked (anti-bot).

    HEAD first, GET fallback when the board rejects HEAD.
    """
    trusted = is_trusted_domain(url)
    if not _URL_RE.match(url or ""):
        return LinkStatus(url, False, 0, trusted, "Malformed URL", dead=True)

    headers = {"User-Agent": _BROWSER_UA}
    try:
        resp = requests.head(url, timeout=VERIFY_TIMEOUT, allow_redirects=True, headers=headers)
        if resp.status_code in _BLOCKED_STATUSES or resp.status_code >= 500:
            resp = requests.get(
                url, timeout=VERIFY_TIMEOUT, allow_redirects=True,
                headers=headers, stream=True,
            )
            resp.close()
        code = resp.status_code
        if code < 400:
            return LinkStatus(url, True, code, trusted, "OK")
        if code in _DEAD_STATUSES:
            return LinkStatus(url, False, code, trusted, f"HTTP {code} — posting gone", dead=True)
        # 403/429/999/5xx… — board refused us, job status unknown
        return LinkStatus(url, False, code, trusted,
                          f"HTTP {code} — blocked by board, not confirmed dead", blocked=True)
    except requests.exceptions.Timeout:
        return LinkStatus(url, False, 0, trusted,
                          f"Timeout after {VERIFY_TIMEOUT}s", blocked=True)
    except requests.exceptions.RequestException as exc:
        return LinkStatus(url, False, 0, trusted, f"Request error: {exc}", blocked=True)


def verify_links(urls: list[str], *, skip_known_dead: bool = True) -> dict[str, LinkStatus]:
    """Verify URLs in parallel. Known-dead URLs (jobs store) are skipped and
    reported invalid; newly dead URLs are recorded for future runs."""
    unique = list(dict.fromkeys(u for u in urls if u))
    results: dict[str, LinkStatus] = {}

    dead: set[str] = set()
    if skip_known_dead:
        try:
            dead = jobs_store.known_dead_urls(unique)
        except Exception:
            dead = set()
    for url in dead:
        results[url] = LinkStatus(url, False, 0, is_trusted_domain(url),
                                  "Known dead link (cached)", dead=True)

    to_check = [u for u in unique if u not in dead]
    if to_check:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(to_check))) as pool:
            for status in pool.map(check_link, to_check):
                results[status.url] = status

    # Cache only CONFIRMED-dead links (404/410). Blocked links (403/999/conn
    # errors) must never be cached as dead — the posting is usually alive.
    newly_dead = [s.url for s in results.values() if s.dead and s.url not in dead]
    if newly_dead:
        try:
            jobs_store.mark_dead(newly_dead)
        except Exception:
            pass

    return results
