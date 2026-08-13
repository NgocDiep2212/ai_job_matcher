"""Ranking regression eval — the known "AI Automation Engineer vs Java/Golang
Backend" failure mode (docs/ARCHITECTURE.md #9), as a ranking assertion.

Why this shape, not a single `assert score < threshold`:
  The product decision that matters is `select_top_matches`'s binary cut at
  `HJ_MIN_MATCH_SCORE` plus the resulting order — not whether any one job's
  `skill_overlap` is "correct" in some absolute sense (there is no ground
  truth for that). So this eval scores a real profile against a pool of
  clearly-on-domain and clearly-off-domain jobs together, in one batch, and
  asserts the *ranking*: every on-domain job must outscore every off-domain
  job, and `select_top_matches` must keep all positives and drop all
  negatives. A regression that inflates one off-domain job's score without
  touching the others would slip past a single-sample threshold check but
  gets caught here.

Fixture data: the profile and all job fields below are copied verbatim from
a real `outputs/run_trace.json` (see pipeline.trace) — not hand-invented —
so the eval reflects what the pipeline actually extracts, not an idealized
guess at it.

Unlike scripts/smoke_test.py (offline, free, safe for every commit), this
makes ONE real batched Haiku call — costs a small amount of API credit and
requires ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL to be configured. Run before
touching match.py's prompt or scoring weights, not on every commit.

Usage: uv run python scripts/eval_ranking.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# override=True: a stray ANTHROPIC_BASE_URL already present in the shell
# (e.g. the sandbox's own Anthropic env) must not win over .env's proxy URL —
# same footgun documented in pipeline.py, hit for real while building this file.
from dotenv import load_dotenv

load_dotenv(override=True)

from hunt_job.schemas import CVProfile, JobItem
from hunt_job.steps.match import score_jobs, select_top_matches
from hunt_job import settings as settings_mod

failures = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)


# ── Fixture: real profile from a captured run (junior AI Automation Engineer,
# 1.5y exp, n8n/PHP/Playwright/React skills — see outputs/run_trace.json) ─────
PROFILE = CVProfile(
    domain="AI Automation Engineering",
    experience_level="junior",
    years_experience="1.5 years",
    title_groups=["AI Automation Engineer", "Integration Engineer", "Python Developer"],
    skills={
        "AI & LLM Platforms": ["CrewAI", "Claude", "ChatGPT", "Gemini", "Cursor", "Leonardo AI"],
        "Automation & Integration": ["n8n", "REST API", "Webhook", "Zernio", "Jenkins"],
        "Backend Development": ["PHP", "Laravel", "CakePHP"],
        "Frontend & UI": ["Streamlit", "React", "TailwindCSS", "JavaScript"],
        "Testing & QA": ["Playwright", "E2E Testing"],
        "Infrastructure & DevOps": ["Docker", "GCP", "MySQL"],
        "Data & ML Tools": ["Pydantic", "Tesseract OCR", "SerperDev API"],
        "APIs & Integrations": ["TikTok API", "Google PageSpeed"],
    },
    strengths=[
        "Shipped production multi-agent AI system with complete ownership from design to deployment",
        "Cost optimization mindset: engineered tiered LLM strategy reducing per-run cost to $0.05-0.10",
    ],
    gaps=[
        "Limited scale: all experience from solo projects or small team environments",
        "No demonstrated experience with monitoring, logging, or observability platforms",
    ],
)

# Core positives: unambiguous domain/skill match (n8n automation; Python+
# Playwright directly in profile skills) — the pipeline scored these 70-78%
# in two separate live runs, comfortably above the bar both times.
CORE_POSITIVE_JOBS = [
    JobItem(
        title="AI Automation Engineer (n8n)", company="fram^", job_category="AI Automation",
        location="Ho Chi Minh City, Vietnam",
        required_skills=["n8n", "JavaScript", "TypeScript", "Python", "REST APIs"],
        challenges=["Build and maintain automation workflows across multiple API and database systems"],
    ),
    JobItem(
        title="Senior Test Automation Engineer (Python, Playwright)",
        company="Bosch Global Software Technologies", job_category="QA Automation",
        location="Ho Chi Minh, Vietnam",
        required_skills=["Python", "Playwright"],
    ),
]

# Lateral positive: only ~2/5 required skills overlap (Python, React) and a
# different specialization ("Full-Stack AI Engineering" vs the candidate's
# automation focus) — a genuinely borderline case. Across two live runs this
# scored 72 and 48: comfortably above every negative both times (48 > 26),
# but not reliably above min_match_score. That instability is real LLM
# scoring variance on a gray-zone case, not a bug — so it's only held to the
# ranking assertion below, never to "must clear the threshold".
LATERAL_POSITIVE_JOBS = [
    JobItem(
        title="Software Engineer", company="SWARA", job_category="Full-Stack AI Engineering",
        location="Remote", salary="$80k - $90k",
        required_skills=["Python", "TypeScript", "SQL", "React", "Next.js"],
        challenges=["Building scalable infrastructure for AI job matching engine"],
    ),
]

POSITIVE_JOBS = CORE_POSITIVE_JOBS + LATERAL_POSITIVE_JOBS

# Off-domain: real postings the pipeline scored 16-18% in the same run —
# this is the "Java/Golang Backend" failure-mode shape, with real titles.
NEGATIVE_JOBS = [
    JobItem(
        title="Senior RTL Design Engineer", company="BOS Semiconductors",
        job_category="Semiconductor Design", location="Ho Chi Minh City, Vietnam",
        required_skills=["Synopsys", "RTL", "STA", "Synthesis", "PCIe"],
    ),
    JobItem(
        title="BIM Engineer", company="Cong ty TNHH GBC Engineers Viet Nam",
        job_category="BIM Engineering",
        required_skills=["Revit", "Allplan", "Tekla"],
    ),
    JobItem(
        title="Senior RAN Automation Engineer", company="Cong Ty TNHH Trace - Tec Viet Nam",
        job_category="RAN Automation", location="Hanoi",
        required_skills=["RAN"],
    ),
    JobItem(
        title="Embedded Android Engineer", company="Cong ty Co Phan Ban Vien",
        job_category="Android Engineering", location="Ho Chi Minh",
        required_skills=["Android"],
    ),
]


def main() -> int:
    print(f"[eval_ranking] scoring {len(POSITIVE_JOBS)} positive + {len(NEGATIVE_JOBS)} "
          f"negative jobs against 1 profile — real LLM call, costs API credit\n")

    all_jobs = POSITIVE_JOBS + NEGATIVE_JOBS
    scored, usages = score_jobs(all_jobs, PROFILE, "No specific preferences")
    by_title = {m.job.title: m for m in scored}

    print("=== full breakdown ===")
    for m in sorted(scored, key=lambda m: -m.match_score):
        tag = "POS" if m.job.title in {j.title for j in POSITIVE_JOBS} else "NEG"
        print(
            f"[{tag}] {m.match_score:>3} (skill={m.skill_overlap} role={m.role_fit} "
            f"pref={m.preference_alignment} gaps={m.hard_skill_gaps}) "
            f"{m.job.title!r} — {m.match_reason}"
        )
    print()

    pos_scores = [by_title[j.title].match_score for j in POSITIVE_JOBS if j.title in by_title]
    neg_scores = [by_title[j.title].match_score for j in NEGATIVE_JOBS if j.title in by_title]

    check("all positive jobs returned a score", len(pos_scores) == len(POSITIVE_JOBS))
    check("all negative jobs returned a score", len(neg_scores) == len(NEGATIVE_JOBS))

    if pos_scores and neg_scores:
        check(
            f"ranking: min(positive)={min(pos_scores)} > max(negative)={max(neg_scores)}",
            min(pos_scores) > max(neg_scores),
        )

    min_score = settings_mod.settings.min_match_score
    for j in CORE_POSITIVE_JOBS:
        m = by_title.get(j.title)
        if m:
            check(f"core positive clears {min_score}%: {j.title!r} ({m.match_score})", m.match_score >= min_score)
    for j in NEGATIVE_JOBS:
        m = by_title.get(j.title)
        if m:
            check(f"negative filtered out: {j.title!r} ({m.match_score})", m.match_score < min_score)

    selected, weak_fallback, audit = select_top_matches(scored)
    selected_titles = {m.job.title for m in selected}
    check("select_top_matches: no weak fallback (strong matches exist)", not weak_fallback)
    check(
        "select_top_matches: every core positive selected",
        all(j.title in selected_titles for j in CORE_POSITIVE_JOBS),
    )
    check(
        "select_top_matches: no negative selected",
        not any(j.title in selected_titles for j in NEGATIVE_JOBS),
    )

    print(f"\n[eval_ranking] LLM calls: {len(usages)}, total tokens: "
          f"{sum(u.total_tokens for u in usages):,}")

    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
