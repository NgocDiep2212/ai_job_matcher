"""Offline smoke test for the refactored pipeline (no network / LLM calls)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

failures = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)


# ── verify: hostname-based trusted domain ─────────────────────────────────────
from hunt_job.steps.verify import is_trusted_domain

check("trusted: linkedin.com", is_trusted_domain("https://www.linkedin.com/jobs/view/123"))
check("trusted: subdomain", is_trusted_domain("https://vn.indeed.com/job/x"))
check("untrusted: substring attack", not is_trusted_domain("https://linkedin.com.evil.xyz/job"))
check("untrusted: random", not is_trusted_domain("https://example.com/job"))
check("untrusted: malformed", not is_trusted_domain("not-a-url"))
check("trusted: seek.com.au", is_trusted_domain("https://www.seek.com.au/job/1"))

# ── match: deterministic scoring math ─────────────────────────────────────────
from hunt_job.schemas import JobScore
from hunt_job.steps.match import compute_match

score = JobScore(index=0, skill_overlap=80, role_fit=70, preference_alignment=60)
m, p = compute_match(score)
check("match math 0.4*80+0.35*70+0.25*60=71.5->72", m == 72)
check("prob base = match", p == 72)

score2 = JobScore(index=0, skill_overlap=100, role_fit=100, preference_alignment=100,
                  salary_above_expectation=True)
m2, p2 = compute_match(score2)
check("match capped inputs -> 100", m2 == 100)
check("prob capped at 95", p2 == 95)

score3 = JobScore(index=0, skill_overlap=50, role_fit=50, preference_alignment=50,
                  hard_skill_gaps=2, soft_mismatches=1)
m3, p3 = compute_match(score3)
check("hard gaps reduce prob (50-25-5=20)", m3 == 50 and p3 == 20)

score4 = JobScore(index=0, skill_overlap=0, role_fit=0, preference_alignment=0,
                  hard_skill_gaps=5)
_, p4 = compute_match(score4)
check("prob floor at 0", p4 == 0)

# ── search: query planner ─────────────────────────────────────────────────────
from hunt_job.schemas import CVProfile
from hunt_job.steps.search import plan_queries, _detect_region

profile = CVProfile(
    domain="Software Engineering", experience_level="senior",
    title_groups=["AI Engineer", "Backend Developer"],
    skills={"AI/ML": ["LangChain", "RAG"], "Backend": ["Python", "FastAPI"]},
)
queries = plan_queries(profile, "Ho Chi Minh City, Vietnam")
check("planner: >=6 queries", len(queries) >= 6)
check("planner: all site: queries", all(q.startswith("site:") for q in queries))
check("planner: vietnam boards used", any("vietnamworks" in q or "topcv" in q for q in queries))
check("planner: tech boards added", any("itviec" in q or "topdev" in q or "wellfound" in q for q in queries))
check("planner: no duplicate queries", len(set(queries)) == len(queries))
platforms_used = {q.split()[0] for q in queries}
check("planner: >=4 distinct platforms", len(platforms_used) >= 4)
check("region: singapore", _detect_region("Singapore") == "singapore")
check("region: global fallback", _detect_region("Berlin, Germany") == "global")

mk_profile = CVProfile(domain="Digital Marketing", title_groups=["SEO Specialist"])
mk_queries = plan_queries(mk_profile, "Hanoi, Vietnam")
check("planner: non-tech skips itviec", not any("itviec" in q for q in mk_queries))

# ── report: template render with data ─────────────────────────────────────────
from hunt_job.schemas import ImproveSuggestions, JobItem, MatchedJob, RewrittenBullet
from hunt_job.steps.report import build_report

matched = [
    MatchedJob(
        job=JobItem(
            title="AI Engineer", company="Acme", job_category="AI/ML",
            salary="$2000-3000", benefits="remote, bonus", location="HCMC",
            posted_date="2026-06-20", link="https://itviec.com/job/ai-1",
            link_verified=True,
            required_skills=["Python", "LangChain", "Kubernetes"],
            challenges=["Scaling RAG"],
        ),
        match_score=85, apply_probability=80,
        match_reason="Strong skill overlap", top_missing_skill="Kubernetes",
    ),
    MatchedJob(
        job=JobItem(
            title="Backend Dev", company="Beta | Corp", job_category="Backend",
            link="https://topcv.vn/job/2", link_verified=True,
            required_skills=["Python", "FastAPI"],
        ),
        match_score=70, apply_probability=60,
        match_reason="Good fit", top_missing_skill="None",
    ),
]
improvements = ImproveSuggestions(
    rewritten_bullets=[RewrittenBullet(original="did stuff", improved="Led X to Y")],
    missing_skills=["Kubernetes"], keywords_to_add=["RAG"],
    quick_wins=["Add metrics"], executive_summary="Senior AI engineer, strong matches.",
    action_plan=["Apply to Acme"],
)
md = build_report(matched, profile, improvements, job_preferences="Remote only")
check("report: exact link present", "https://itviec.com/job/ai-1" in md)
check("report: verified badge", "✅ Verified" in md)
check("report: skill frequency (Python x2)", "| Python | 2 | ✅ |" in md)
check("report: missing skill flagged", "Kubernetes" in md)
check("report: exec summary", "Senior AI engineer" in md)
check("report: action plan", "1. Apply to Acme" in md)
check("report: challenges section", "Scaling RAG" in md)
check("report: notes", "Links were verified" in md)

# ── jobs_store: dedup + dead-link cache ───────────────────────────────────────
from hunt_job.utils import jobs_store

with tempfile.TemporaryDirectory() as tmp:
    db = os.path.join(tmp, "jobs.db")
    jobs_store.record_jobs([matched[0].job, matched[1].job], db_path=db)
    seen = jobs_store.seen_urls(
        ["https://itviec.com/job/ai-1", "https://other.com/x"], db_path=db)
    check("store: seen url found", "https://itviec.com/job/ai-1" in seen)
    check("store: unseen url absent", "https://other.com/x" not in seen)

    jobs_store.mark_dead(["https://dead.com/gone"], db_path=db)
    dead = jobs_store.known_dead_urls(
        ["https://dead.com/gone", "https://itviec.com/job/ai-1"], db_path=db)
    check("store: dead url cached", "https://dead.com/gone" in dead)
    check("store: alive url not dead", "https://itviec.com/job/ai-1" not in dead)

    # re-recording a dead job revives it
    jobs_store.record_jobs([JobItem(title="t", company="c", link="https://dead.com/gone")], db_path=db)
    dead2 = jobs_store.known_dead_urls(["https://dead.com/gone"], db_path=db)
    check("store: revived job not dead", "https://dead.com/gone" not in dead2)

# ── cv_cache: version + TTL ───────────────────────────────────────────────────
import hunt_job.utils.cv_cache as cv_cache

with tempfile.TemporaryDirectory() as tmp:
    cv_cache._CACHE_DIR = tmp
    h = cv_cache.get_cv_hash("my cv text")
    cv_cache.save_cache("profile", h, {"domain": "X"}, version="v1")
    check("cache: hit same version", cv_cache.load_cache("profile", h, version="v1") == {"domain": "X"})
    check("cache: miss other version", cv_cache.load_cache("profile", h, version="v2") is None)
    check("cache: miss other hash", cv_cache.load_cache("profile", "beef", version="v1") is None)
    check("cache: ttl=0 disables expiry", cv_cache.load_cache("profile", h, version="v1", ttl_days=0) == {"domain": "X"})

# ── enrich: date sorting ──────────────────────────────────────────────────────
from hunt_job.steps.enrich import sort_jobs_newest_first

jobs = [
    JobItem(title="old", company="c", posted_date="2026-05-01"),
    JobItem(title="new", company="c", posted_date="2026-06-25"),
    JobItem(title="nodate", company="c"),
]
ordered = sort_jobs_newest_first(jobs)
check("sort: newest first", ordered[0].title == "new")
check("sort: undated last", ordered[-1].title == "nodate")

print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
