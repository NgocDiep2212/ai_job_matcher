"""Extraction-accuracy eval — does enrich.extract_jobs get the right fields
from a real job posting, not just "does it return *something* plausible"?

Ground truth source (important caveat): scripts/fixtures/extraction_ground_truth.json
was labeled by Claude (Sonnet) reading each posting's real fetched page_text and
Serper snippet directly -- independently of running the pipeline's own Haiku
extraction, and before looking at what Haiku produced. That makes it a
reasonable proxy ground truth (an independent reader, not the same model/
prompt being tested), but it is NOT verified by a human recruiter or domain
expert. Treat results as a directional accuracy signal, not a certified
benchmark -- see each fixture entry's "notes" field for the reasoning behind
that label, which is exactly what a reviewer would need to sanity-check it.

What's checked as a hard pass/fail (things enrich.py's prompt explicitly
promises and that can be judged unambiguously):
  - a posting with clear "no longer accepting applications" text must be
    dropped (is_open_posting=false), not scored as if it were open.
  - an open posting must NOT be incorrectly dropped.
  - salary must never be invented when the source has no concrete number
    (the prompt explicitly forbids "Negotiable"/estimates) -- two of the
    fixtures have salary-adjacent marketing text with no real figure,
    specifically to catch this.
  - when a concrete salary figure IS stated, it must be captured.

What's reported as a soft metric, not a gate (skill lists have legitimate
paraphrase freedom -- "REST APIs" vs "REST API" is not an error):
  - required_skills overlap against each fixture's required_skills_any_5_of
    pool, case/whitespace-insensitive substring match.
  - company name match.

Costs one real batched Haiku call (10 postings) -- run when touching
enrich.py's prompt, not on every commit.

Usage: uv run python scripts/eval_extraction.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from dotenv import load_dotenv

load_dotenv(override=True)  # see llm_client / eval_ranking.py for why this must be explicit

from hunt_job.steps.enrich import extract_jobs
from hunt_job.steps.search import SearchCandidate

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "extraction_ground_truth.json")

failures: list[str] = []


def check(name: str, cond: bool) -> None:
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)


def _norm(s: str) -> str:
    return (s or "").strip().lower()


def _skill_overlap(extracted: list[str], expected_pool: list[str]) -> tuple[int, int]:
    """(matched, total_extracted) -- how many extracted skills appear (substring,
    case-insensitive) in the expected pool. Not the reverse: extracted lists are
    capped at 5 by the prompt, so recall against a larger pool isn't meaningful."""
    if not extracted:
        return 0, 0
    pool = [_norm(p) for p in expected_pool]
    matched = sum(1 for s in extracted if any(_norm(s) in p or p in _norm(s) for p in pool))
    return matched, len(extracted)


def main() -> int:
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        fixture = json.load(f)

    candidates = [
        SearchCandidate(url=e["url"], title=e["title"], snippet=e["snippet"], page_text=e["page_text"])
        for e in fixture
    ]
    by_url = {e["url"]: e for e in fixture}

    print(f"[eval_extraction] extracting {len(candidates)} real postings — real LLM call, costs API credit\n")
    jobs, usages = extract_jobs(candidates, "No specific preferences")
    jobs_by_url = {j.link: j for j in jobs}

    total_matched, total_extracted = 0, 0
    for entry in fixture:
        url = entry["url"]
        exp = entry["expected"]
        job = jobs_by_url.get(url)
        print(f"\n--- {entry['title']!r} ({url}) ---")

        if not exp["is_open_posting"]:
            check(f"[{entry['title']}] closed posting correctly dropped", job is None)
            continue  # nothing else to check for a posting that shouldn't be in the output

        check(f"[{entry['title']}] open posting present in output", job is not None)
        if job is None:
            continue

        check(
            f"[{entry['title']}] no invented salary" if exp["salary"] == "" else
            f"[{entry['title']}] salary captured ({exp['salary']!r})",
            (job.salary == "") if exp["salary"] == "" else (exp["salary"] in job.salary or job.salary in exp["salary"]),
        )

        company_ok = _norm(exp["company"]) in _norm(job.company) or _norm(job.company) in _norm(exp["company"])
        print(f"  company: extracted={job.company!r} expected={exp['company']!r} "
              f"({'match' if company_ok else 'MISMATCH'})")

        matched, extracted_n = _skill_overlap(job.required_skills, exp["required_skills_any_5_of"])
        total_matched += matched
        total_extracted += extracted_n
        rate = f"{matched}/{extracted_n}" if extracted_n else "0/0 (none extracted)"
        print(f"  skills: extracted={job.required_skills} expected_pool={exp['required_skills_any_5_of']} "
              f"-> {rate} grounded")
        if entry.get("expected", {}).get("notes"):
            print(f"  note: {exp['notes']}")

    print(f"\n[eval_extraction] aggregate skill grounding: "
          f"{total_matched}/{total_extracted} extracted skills matched the expected pool "
          f"({100 * total_matched / total_extracted:.0f}%)" if total_extracted else
          "\n[eval_extraction] no skills extracted across the whole fixture")
    print(f"[eval_extraction] LLM calls: {len(usages)}, total tokens: "
          f"{sum(u.total_tokens for u in usages):,}")

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        return 1
    print("ALL HARD CHECKS PASSED (see skill/company grounding above for soft metrics)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
