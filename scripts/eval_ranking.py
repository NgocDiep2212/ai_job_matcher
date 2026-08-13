"""Ranking regression eval — the known "AI Automation Engineer vs Java/Golang
Backend" failure mode (docs/ARCHITECTURE.md #9), as a ranking assertion,
repeated across a few different CV domains.

Why this shape, not a single `assert score < threshold`:
  The product decision that matters is `select_top_matches`'s binary cut at
  `HJ_MIN_MATCH_SCORE` plus the resulting order — not whether any one job's
  `skill_overlap` is "correct" in some absolute sense (there is no ground
  truth for that). So each scenario below scores one profile against a pool
  of clearly-on-domain and clearly-off-domain jobs together, in one batch,
  and asserts the *ranking*: every on-domain job must outscore every
  off-domain job, and `select_top_matches` must keep all core positives and
  drop all negatives. A regression that inflates one off-domain job's score
  without touching the others would slip past a single-sample threshold
  check but gets caught here.

Why more than one scenario:
  The original AI-Automation-Engineer scenario is fixture data copied
  verbatim from a real `outputs/run_trace.json` — the most trustworthy kind
  of fixture, but only one domain/seniority combination. A regression in,
  say, how non-tech domains get scored (weight tuning, prompt wording that
  quietly assumes a tech CV) would pass that scenario and still ship. The
  Marketing and Finance scenarios are hand-written (no real trace captured
  for those CVs yet) but follow the same profile/skills shape
  scripts/smoke_test.py already uses for non-tech search-planner fixtures —
  swap in a real captured trace for either whenever one exists.

Unlike scripts/smoke_test.py (offline, free, safe for every commit), this
makes one real batched Haiku call per scenario — costs a small amount of
API credit and requires ANTHROPIC_API_KEY / ANTHROPIC_BASE_URL to be
configured. Run before touching match.py's prompt or scoring weights, not
on every commit.

Usage: uv run python scripts/eval_ranking.py
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# override=True: a stray ANTHROPIC_BASE_URL already present in the shell
# (e.g. the sandbox's own Anthropic env) must not win over .env's proxy URL —
# same footgun documented in pipeline.py, hit for real while building this file.
from dotenv import load_dotenv

load_dotenv(override=True)

from hunt_job.schemas import CVProfile, JobItem
from hunt_job.steps.match import score_jobs, select_top_matches
from hunt_job import settings as settings_mod

failures: list[str] = []


def check(name: str, cond: bool) -> None:
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)


@dataclass
class Scenario:
    name: str
    profile: CVProfile
    core_positives: list[JobItem]           # must both outrank negatives AND clear min_match_score
    negatives: list[JobItem]                # must both be outranked AND fall below min_match_score
    lateral_positives: list[JobItem] = field(default_factory=list)  # ranking only, no threshold requirement


# ── Scenario 1: junior AI Automation Engineer — profile and all job fields
# copied verbatim from a real outputs/run_trace.json, not hand-invented. ──────
AI_AUTOMATION_SCENARIO = Scenario(
    name="AI Automation Engineer (real trace data)",
    profile=CVProfile(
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
    ),
    # Unambiguous domain/skill match (n8n automation; Python+Playwright
    # directly in profile skills) — scored 70-78% in two separate live runs.
    core_positives=[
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
    ],
    # Only ~2/5 required skills overlap and a different specialization — a
    # genuinely borderline case that scored 72 and 48 across two live runs:
    # comfortably above every negative both times, but not reliably above
    # min_match_score. That instability is real LLM scoring variance on a
    # gray-zone case, not a bug, so it's ranking-only.
    lateral_positives=[
        JobItem(
            title="Software Engineer", company="SWARA", job_category="Full-Stack AI Engineering",
            location="Remote", salary="$80k - $90k",
            required_skills=["Python", "TypeScript", "SQL", "React", "Next.js"],
            challenges=["Building scalable infrastructure for AI job matching engine"],
        ),
    ],
    # Real postings the pipeline scored 12-20% in the same live runs — the
    # "Java/Golang Backend" failure-mode shape, with real titles.
    negatives=[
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
    ],
)

# ── Scenario 2: mid-level Digital Marketing — hand-written, same
# profile/skills shape as smoke_test.py's non-tech search-planner fixture
# (mk_profile). No real captured trace for this domain yet. ──────────────────
MARKETING_SCENARIO = Scenario(
    name="Digital Marketing (synthetic)",
    profile=CVProfile(
        domain="Digital Marketing",
        experience_level="mid",
        years_experience="3 years",
        title_groups=["SEO Specialist", "Digital Marketing Executive", "Content Marketing Manager"],
        skills={
            "SEO & Analytics": ["Google Analytics", "SEMrush", "Ahrefs", "Google Search Console"],
            "Content": ["Content Strategy", "Copywriting", "Editorial Calendar"],
            "Paid Media": ["Google Ads", "Facebook Ads Manager"],
            "Tools": ["HubSpot", "Mailchimp", "WordPress"],
        },
    ),
    core_positives=[
        JobItem(
            title="SEO Specialist", company="GrowthCo", job_category="Digital Marketing",
            required_skills=["Google Analytics", "SEMrush", "Content Strategy"],
        ),
        JobItem(
            title="Digital Marketing Executive", company="BrandWorks", job_category="Digital Marketing",
            required_skills=["Google Ads", "Facebook Ads Manager", "Content Strategy"],
        ),
    ],
    negatives=[
        JobItem(
            title="Backend Java Developer", company="TechStack Vietnam", job_category="Backend Development",
            required_skills=["Java", "Spring Boot", "Kubernetes"],
        ),
        JobItem(
            title="Structural Civil Engineer", company="BuildRight Construction", job_category="Civil Engineering",
            required_skills=["AutoCAD", "Revit", "Structural Analysis"],
        ),
        JobItem(
            title="Warehouse Operations Manager", company="LogiFlow", job_category="Logistics",
            required_skills=["Inventory Management", "Forklift Certification", "SAP WM"],
        ),
    ],
)

# ── Scenario 3: senior Finance/Accounting — same rationale as Marketing. ─────
FINANCE_SCENARIO = Scenario(
    name="Finance & Accounting (synthetic)",
    profile=CVProfile(
        domain="Finance & Accounting",
        experience_level="senior",
        years_experience="7 years",
        title_groups=["Financial Analyst", "Senior Accountant", "FP&A Manager"],
        skills={
            "Accounting": ["IFRS", "VAS", "Financial Reporting", "Reconciliation"],
            "Analysis": ["Financial Modeling", "Excel", "Power BI", "Budgeting"],
            "Systems": ["SAP", "Oracle Financials", "QuickBooks"],
        },
    ),
    core_positives=[
        JobItem(
            title="Financial Analyst", company="Meridian Capital", job_category="Finance",
            required_skills=["Financial Modeling", "Excel", "Budgeting"],
        ),
        JobItem(
            title="Senior Accountant", company="Vantage Holdings", job_category="Accounting",
            required_skills=["IFRS", "Financial Reporting", "Reconciliation"],
        ),
    ],
    negatives=[
        JobItem(
            title="Frontend React Developer", company="PixelForge", job_category="Frontend Development",
            required_skills=["React", "TypeScript", "CSS"],
        ),
        JobItem(
            title="Mechanical Design Engineer", company="Precision Dynamics", job_category="Mechanical Engineering",
            required_skills=["SolidWorks", "CAD", "GD&T"],
        ),
        JobItem(
            title="Warehouse Operations Manager", company="LogiFlow", job_category="Logistics",
            required_skills=["Inventory Management", "Forklift Certification", "SAP WM"],
        ),
    ],
)

SCENARIOS = [AI_AUTOMATION_SCENARIO, MARKETING_SCENARIO, FINANCE_SCENARIO]


def run_scenario(scenario: Scenario) -> int:
    """Score one scenario's jobs in a single batch call; return usage count."""
    positives = scenario.core_positives + scenario.lateral_positives
    all_jobs = positives + scenario.negatives

    print(f"\n=== {scenario.name} — {len(positives)} positive + {len(scenario.negatives)} negative ===")
    scored, usages = score_jobs(all_jobs, scenario.profile, "No specific preferences")
    by_title = {m.job.title: m for m in scored}

    for m in sorted(scored, key=lambda m: -m.match_score):
        tag = "POS" if m.job.title in {j.title for j in positives} else "NEG"
        print(
            f"  [{tag}] {m.match_score:>3} (skill={m.skill_overlap} role={m.role_fit} "
            f"pref={m.preference_alignment}) {m.job.title!r} — {m.match_reason}"
        )

    pos_scores = [by_title[j.title].match_score for j in positives if j.title in by_title]
    neg_scores = [by_title[j.title].match_score for j in scenario.negatives if j.title in by_title]

    check(f"[{scenario.name}] all positives scored", len(pos_scores) == len(positives))
    check(f"[{scenario.name}] all negatives scored", len(neg_scores) == len(scenario.negatives))
    if pos_scores and neg_scores:
        check(
            f"[{scenario.name}] ranking: min(positive)={min(pos_scores)} > max(negative)={max(neg_scores)}",
            min(pos_scores) > max(neg_scores),
        )

    min_score = settings_mod.settings.min_match_score
    for j in scenario.core_positives:
        m = by_title.get(j.title)
        if m:
            check(f"[{scenario.name}] core positive clears {min_score}%: {j.title!r} ({m.match_score})",
                  m.match_score >= min_score)
    for j in scenario.negatives:
        m = by_title.get(j.title)
        if m:
            check(f"[{scenario.name}] negative filtered out: {j.title!r} ({m.match_score})",
                  m.match_score < min_score)

    selected, weak_fallback, _audit = select_top_matches(scored)
    selected_titles = {m.job.title for m in selected}
    check(f"[{scenario.name}] select_top_matches: no weak fallback", not weak_fallback)
    check(f"[{scenario.name}] select_top_matches: every core positive selected",
          all(j.title in selected_titles for j in scenario.core_positives))
    check(f"[{scenario.name}] select_top_matches: no negative selected",
          not any(j.title in selected_titles for j in scenario.negatives))

    return len(usages)


def main() -> int:
    print(f"[eval_ranking] {len(SCENARIOS)} scenario(s), one real batched Haiku call "
          f"each — costs API credit\n")

    total_calls = sum(run_scenario(s) for s in SCENARIOS)

    print(f"\n[eval_ranking] total LLM calls: {total_calls}")
    print()
    if failures:
        print(f"{len(failures)} FAILURES: {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
