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
check("hard gaps reduce prob (50-20-5=25)", m3 == 50 and p3 == 25)

score4 = JobScore(index=0, skill_overlap=0, role_fit=0, preference_alignment=0,
                  hard_skill_gaps=5)
_, p4 = compute_match(score4)
check("prob floor at 0", p4 == 0)

# ── match: score_jobs guards (extracted so they're testable without an LLM call) ──
from hunt_job.schemas import JobItem as _GuardJobItem
from hunt_job.steps.match import apply_low_confidence_cap, filter_verbatim_matched_skills
from hunt_job import settings as _settings_mod

_cap = _settings_mod.settings.min_match_score - 1

# empty required_skills AND empty company (blocked/empty page) -> capped below min_match_score,
# even if the LLM's title-only judgment scored it as a strong match.
blocked_job = _GuardJobItem(title="X", company="", required_skills=[])
capped_score, capped_prob = apply_low_confidence_cap(blocked_job, match_score=85, apply_prob=80)
check("low-confidence cap: blocked page score capped", capped_score == _cap)
check("low-confidence cap: blocked page prob capped", capped_prob == _cap)

# real company present -> no cap, even with empty required_skills
company_only_job = _GuardJobItem(title="X", company="Acme", required_skills=[])
uncapped_score, uncapped_prob = apply_low_confidence_cap(company_only_job, match_score=85, apply_prob=80)
check("low-confidence cap: company present -> untouched", uncapped_score == 85 and uncapped_prob == 80)

# real required_skills present -> no cap, even with empty company
skills_only_job = _GuardJobItem(title="X", company="", required_skills=["Python"])
uncapped2_score, uncapped2_prob = apply_low_confidence_cap(skills_only_job, match_score=85, apply_prob=80)
check("low-confidence cap: skills present -> untouched", uncapped2_score == 85 and uncapped2_prob == 80)

# matched_skills guard: only verbatim (case-insensitive) subset of required_skills survives —
# an LLM inventing a skill not in the posting must not leak into the report.
guard_job = _GuardJobItem(title="X", company="Acme", required_skills=["Python", "LangChain"])
filtered = filter_verbatim_matched_skills(guard_job, ["python", "Kubernetes", "LangChain "])
check("matched_skills guard: case-insensitive verbatim kept", "python" in filtered and "LangChain " in filtered)
check("matched_skills guard: invented skill dropped", "Kubernetes" not in filtered)
check("matched_skills guard: kept exactly the 2 real matches", len(filtered) == 2)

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

# itviec/topdev queries must use unquoted short keywords (not long quoted titles)
itviec_queries = [q for q in queries if "itviec" in q or "topdev" in q]
check("planner: itviec uses keyword mode (no quotes)", all('"' not in q for q in itviec_queries))

# wellfound/vietnamworks use exact quoted titles
quoted_queries = [q for q in queries if "vietnamworks" in q or "wellfound" in q]
check("planner: vietnamworks uses quoted title", any('"' in q for q in quoted_queries))

check("region: singapore", _detect_region("Singapore") == "singapore")
check("region: global fallback", _detect_region("Berlin, Germany") == "global")

# _title_keywords strips generic suffixes
from hunt_job.steps.search import _needs_keyword_mode, _searchable_title, _title_keywords
check("keywords: strips 'Engineer'", "engineer" not in _title_keywords("AI Automation Engineer").lower())
check("keywords: keeps 'AI Automation'", "AI Automation" in _title_keywords("AI Automation Engineer"))
check("keywords: LLM Application", _title_keywords("LLM Application Engineer") == "LLM Application")
check("searchable: strips paren+amp", _searchable_title("AI Engineer (Chatbot & RAG)") == "AI Engineer")
check("needs_kw: paren title", _needs_keyword_mode("AI Engineer (Chatbot & RAG)"))
check("needs_kw: short clean title false", not _needs_keyword_mode("AI Engineer"))

complex_profile = CVProfile(
    domain="AI Engineering",
    title_groups=["AI Engineer (Chatbot & RAG)", "LLM Application Engineer"],
    skills={"AI": ["LangChain", "RAG"]},
)
complex_queries = plan_queries(complex_profile, "Ho Chi Minh City, Vietnam")
check(
    "complex title: no quoted parenthetical",
    not any("(Chatbot" in q or "Chatbot & RAG" in q for q in complex_queries),
)
vnw_complex = [q for q in complex_queries if "vietnamworks" in q]
check("complex title: vietnamworks keyword mode", bool(vnw_complex) and all('"' not in q for q in vnw_complex))

mk_profile = CVProfile(domain="Digital Marketing", title_groups=["SEO Specialist"])
mk_queries = plan_queries(mk_profile, "Hanoi, Vietnam")
check("planner: non-tech skips itviec", not any("itviec" in q for q in mk_queries))

# ── quality / sonnet fallback threshold ───────────────────────────────────────
from hunt_job.pipeline import needs_quality_fallback
from hunt_job.steps.match import needs_sonnet_fallback

check("quality fallback: 2 matched triggers", needs_quality_fallback(2))
check("quality fallback: 5 matched skips", not needs_quality_fallback(5))
check("quality fallback: 0 matched triggers", needs_quality_fallback(0))
check("sonnet fallback same gate", needs_sonnet_fallback(4) and not needs_sonnet_fallback(5))

# ── title_relevance: seniority penalties ──────────────────────────────────────
from hunt_job.steps.search import title_relevance

junior_profile = CVProfile(
    domain="AI Engineering", experience_level="junior",
    title_groups=["AI Engineer"],
    skills={"AI": ["Python", "LLM APIs"]},
)
mid_profile = CVProfile(
    domain="AI Engineering", experience_level="mid",
    title_groups=["AI Engineer"],
    skills={"AI": ["Python", "LLM APIs"]},
)

score_regular = title_relevance("AI Engineer at Acme", junior_profile)
score_senior = title_relevance("Senior AI Engineer at Acme", junior_profile)
score_intern = title_relevance("AI Engineer Intern at Acme", mid_profile)
score_fresher = title_relevance("AI Automation Engineer Fresher Junior", mid_profile)

check("relevance: over-senior penalized for junior", score_senior < score_regular)
check("relevance: intern penalized for mid", score_intern < score_regular)
check("relevance: fresher penalized for mid", score_fresher < score_regular)

# rank_by_title_relevance must stamp relevance_score onto each candidate (trace/eval
# reads this field — verify it isn't silently left at the dataclass default of 0).
from hunt_job.steps.search import SearchCandidate as _SC, rank_by_title_relevance

_ranked = rank_by_title_relevance(
    [
        _SC(url="https://x/1", title="Java Backend Developer"),
        _SC(url="https://x/2", title="AI Engineer at Acme"),
    ],
    junior_profile,
)
check("rank: sorted descending by relevance_score", _ranked[0].relevance_score >= _ranked[1].relevance_score)
check("rank: on-title candidate scored above off-title", _ranked[0].title == "AI Engineer at Acme")

# ── report: skill frequency uses LLM-judged matched_skills (not string alias) ──
from hunt_job.steps.report import _skill_frequency_rows
from hunt_job.schemas import JobItem as _JobItem, MatchedJob as _MatchedJob

skill_test_jobs = [
    _MatchedJob(
        job=_JobItem(title="A", company="X", required_skills=["LLM", "Prompt Engineering", "Automation"]),
        matched_skills=["LLM", "Prompt Engineering", "Automation"],  # LLM judged candidate has these via "LLM APIs"/"n8n" etc.
    ),
    _MatchedJob(
        job=_JobItem(title="B", company="Y", required_skills=["LLM", "Kubernetes"]),
        matched_skills=["LLM"],  # Kubernetes correctly judged as a real gap
    ),
]
skill_rows_test = {row[0]: row[2] for row in _skill_frequency_rows(skill_test_jobs)}
check("skills: LLM matched via LLM judgment", skill_rows_test["LLM"] is True)
check("skills: Prompt Engineering matched via LLM judgment", skill_rows_test["Prompt Engineering"] is True)
check("skills: Automation matched via LLM judgment", skill_rows_test["Automation"] is True)
check("skills: Kubernetes correctly flagged as gap", skill_rows_test["Kubernetes"] is False)

# LLM inventing a skill outside required_skills must be dropped by score_jobs' guard,
# not surfaced here — verified separately via the match.py filtering logic below.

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
        matched_skills=["Python", "LangChain"],
    ),
    MatchedJob(
        job=JobItem(
            title="Backend Dev", company="Beta | Corp", job_category="Backend",
            link="https://topcv.vn/job/2", link_verified=True,
            required_skills=["Python", "FastAPI"],
        ),
        match_score=70, apply_probability=60,
        match_reason="Good fit", top_missing_skill="None",
        matched_skills=["Python", "FastAPI"],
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

# empty company / no challenges polish
empty_md = build_report(
    [MatchedJob(
        job=JobItem(title="X", company="", link="https://itviec.com/job/x", link_verified=True),
        match_score=60, apply_probability=55,
    )],
    profile,
    ImproveSuggestions(executive_summary="Thin."),
)
check("report: empty company is em dash", "| X | — |" in empty_md)
check(
    "report: empty challenges note",
    "No challenge details extracted" in empty_md,
)

# ── select_top_matches: filter + rank + cap (auditable) ───────────────────────
from hunt_job.steps.match import select_top_matches

_sel = [
    MatchedJob(
        job=JobItem(title=f"J{i}", company="C", link=f"https://itviec.com/sel/{i}"),
        match_score=score,
    )
    for i, score in enumerate([80, 55, 40, 30, 70])
]
picked, weak, audit = select_top_matches(_sel, min_score=50, target=3)
check("select: no weak fallback when strong exist", weak is False)
check("select: only scores >=50", all(m.match_score >= 50 for m in picked))
check("select: capped to target 3", len(picked) == 3)
check("select: sorted desc", picked[0].match_score >= picked[-1].match_score)
check("select: audit dropped count", audit["dropped"] == 2)

weak_only = [
    MatchedJob(
        job=JobItem(title="W", company="C", link="https://itviec.com/w"),
        match_score=40,
    )
]
picked_w, weak_w, _ = select_top_matches(weak_only, min_score=50, target=10, weak_count=2)
check("select: weak fallback when none strong", weak_w is True)
check("select: weak returns the best below bar", len(picked_w) == 1)

# ── settings: weights must sum to 1 ───────────────────────────────────────────
from hunt_job.settings import load_settings

cfg = load_settings()
check("settings: default queries >= 12", cfg.max_queries >= 12)
check("settings: weights sum ~1", abs(cfg.weight_skill + cfg.weight_role + cfg.weight_preference - 1.0) < 1e-6)
check("settings: summary non-empty", "queries=" in cfg.summary())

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

# ── enrich: date sorting + is_open_posting overrides ──────────────────────────
from hunt_job.schemas import EnrichedJobEntry, JobItem
from hunt_job.steps.enrich import (
    is_soft_blocked_page,
    should_keep_as_open,
    sort_jobs_newest_first,
)
from hunt_job.steps.search import SearchCandidate
from hunt_job.tools.job_tools import FALLBACK_SEARCH_TOOLS

jobs = [
    JobItem(title="old", company="c", posted_date="2026-05-01"),
    JobItem(title="new", company="c", posted_date="2026-06-25"),
    JobItem(title="nodate", company="c"),
]
ordered = sort_jobs_newest_first(jobs)
check("sort: newest first", ordered[0].title == "new")
check("sort: undated last", ordered[-1].title == "nodate")

check("soft-block: empty page", is_soft_blocked_page(""))
check("soft-block: login wall", is_soft_blocked_page("Please sign in to continue Join now"))
check("soft-block: real JD body", not is_soft_blocked_page(
    "We are hiring an AI Automation Engineer. Responsibilities include building "
    "RAG pipelines, integrating CRM systems, and maintaining n8n workflows. "
    "Requirements: Python, APIs, 2+ years experience. Apply now."
))

login_cand = SearchCandidate(
    url="https://linkedin.com/jobs/view/1",
    title="AI Automation Engineer",
    snippet="Build RAG pipelines with Python",
    page_text="Sign in to view this job Join now Create an account",
)
closed_cand = SearchCandidate(
    url="https://example.com/job/2",
    title="Old role",
    snippet="This job is no longer available",
    page_text="This job is no longer available",
)
real_cand = SearchCandidate(
    url="https://itviec.com/job/3",
    title="Integration Engineer",
    snippet="Python APIs",
    page_text=(
        "Integration Engineer at Acme. Responsibilities: build APIs. "
        "Requirements: Python, REST. Apply today."
    ),
)
llm_closed = EnrichedJobEntry(index=0, title="AI Automation Engineer", is_open_posting=False)
llm_open = EnrichedJobEntry(index=0, title="Integration Engineer", is_open_posting=True)

check("keep: login wall override", should_keep_as_open(llm_closed, login_cand))
check("drop: clearly closed", not should_keep_as_open(llm_closed, closed_cand))
check("keep: real open page", should_keep_as_open(llm_open, real_cand))
check("drop: llm closed on real page", not should_keep_as_open(llm_closed, real_cand))

tool_names = {t.name for t in FALLBACK_SEARCH_TOOLS}
check("fallback tools include web_search", "web_search" in tool_names)
check("fallback tools include job_search", "job_search" in tool_names)

# ── trace: full-run JSON dump used by eval/debugging (build only, no I/O) ─────
import json as _json

from hunt_job.utils.trace import build_trace

_trace = build_trace(
    location="Ho Chi Minh City, Vietnam",
    job_preferences="Remote only",
    config_summary="queries=16 enrich<=30",
    profile=profile,
    queries=["site:itviec.com AI Engineer"],
    candidates=_ranked,
    enriched_count=1,
    jobs=jobs,
    scored=matched,
    selection_audit={"scored": 2, "kept_strong": 2, "dropped": 0, "returned": 2, "min_score": 50, "target": 10},
    matched=matched,
    weak_fallback=False,
    errors=[],
    elapsed_seconds=12.3,
)
check("trace: is JSON-serializable", bool(_json.dumps(_trace)))
check("trace: candidates carry sent_to_enrich flag", _trace["search"]["candidates"][0]["sent_to_enrich"] is True)
check("trace: scores carry sub-scores (skill_overlap present)", "skill_overlap" in _trace["scores"][0])
check("trace: selection includes weak_fallback", _trace["selection"]["weak_fallback"] is False)

# ── fault injection: LLM/proxy failures must degrade gracefully, not crash ────
# All litellm/chat_model calls below are mocked — no network, no API cost.
# These exercise error paths a normal run almost never hits (a real proxy
# rejecting "thinking", a malformed JSON reply, a batch call raising outright)
# but that we've now hit for real (see pipeline.log 401s during Bước 0/1
# testing) — worth locking down since nothing else in this suite reaches them.
from types import SimpleNamespace
from unittest.mock import patch

from hunt_job.schemas import EnrichedJobList, JobScoreList
from hunt_job.steps.enrich import extract_jobs as _extract_jobs
from hunt_job.steps.match import score_jobs as _score_jobs
from hunt_job.utils import llm_client as _llm_client


def _fake_llm_response(content: str) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=10, completion_tokens=10,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )
    message = SimpleNamespace(content=content)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage)


# chat(): a proxy rejecting the "thinking" param must retry once without it —
# this is the exact shape of a real error already seen from this project's proxy.
with patch("litellm.completion", side_effect=[
    Exception("proxy_api_error: thinking type not supported"),
    _fake_llm_response("hello"),
]) as _mock_completion:
    _text, _usage = _llm_client.chat("prompt", stage="ft_thinking_retry")
    check("chat: thinking-rejection retries and recovers", _text == "hello")
    check("chat: thinking-rejection makes exactly 2 calls", _mock_completion.call_count == 2)
    check(
        "chat: retry call drops the 'thinking' kwarg",
        "thinking" not in _mock_completion.call_args_list[1].kwargs,
    )

# chat(): if the retry ALSO fails, the caller must still see an exception,
# not a silent None/empty result.
with patch("litellm.completion", side_effect=[
    Exception("thinking type not supported"),
    Exception("thinking type not supported (still)"),
]):
    _raised = False
    try:
        _llm_client.chat("prompt", stage="ft_thinking_double_fail")
    except Exception:
        _raised = True
    check("chat: both thinking attempts failing still raises", _raised)

# chat(): a non-"thinking" error (auth, quota, ...) must raise immediately —
# no wasted retry call, matching real 401s seen from the proxy during testing.
with patch("litellm.completion", side_effect=[
    Exception("401 authentication_error: invalid x-api-key"),
    _fake_llm_response("should never be reached"),
]) as _mock_completion2:
    _raised = False
    try:
        _llm_client.chat("prompt", stage="ft_auth_error")
    except Exception:
        _raised = True
    check("chat: non-thinking error raises without retry", _raised)
    check("chat: non-thinking error makes exactly 1 call", _mock_completion2.call_count == 1)

# chat_model(): malformed JSON on the first attempt gets exactly one repair
# retry before giving up — mirrors the JSON-repair retry documented in
# llm_client.chat_model / ARCHITECTURE.md.
with patch("litellm.completion", side_effect=[
    _fake_llm_response("not json at all, sorry"),
    _fake_llm_response('{"scores": []}'),
]) as _mock_completion3:
    _result, _usages = _llm_client.chat_model("prompt", JobScoreList, stage="ft_json_repair")
    check("chat_model: recovers via one repair retry", _result.scores == [])
    check("chat_model: repair retry makes exactly 2 calls", _mock_completion3.call_count == 2)
    check("chat_model: usages list has one entry per call", len(_usages) == 2)

# chat_model(): malformed JSON on BOTH attempts must raise, not return a
# half-built/empty model silently.
with patch("litellm.completion", side_effect=[
    _fake_llm_response("still not json"),
    _fake_llm_response("still not json after repair either"),
]):
    _raised = False
    try:
        _llm_client.chat_model("prompt", JobScoreList, stage="ft_json_repair_fail")
    except Exception:
        _raised = True
    check("chat_model: repair retry also failing raises", _raised)

# enrich.extract_jobs(): one batch's chat_model call raising must not crash
# the whole extraction — it should skip that batch and keep going.
_ft_batch_size = _settings_mod.settings.enrich_jobs_per_llm_call
_ft_candidates = [
    _SC(url=f"https://itviec.com/ft/{i}", title=f"Job {i}", snippet="", page_text="Some real job text.")
    for i in range(_ft_batch_size + 1)  # forces exactly 2 batches
]
with patch(
    "hunt_job.steps.enrich.chat_model",
    side_effect=[
        Exception("proxy_api_error: simulated batch failure"),
        (EnrichedJobList(jobs=[EnrichedJobEntry(index=0, title="Recovered Job", company="Acme", is_open_posting=True)]), []),
    ],
) as _mock_chat_model_enrich:
    _ft_jobs, _ft_usages = _extract_jobs(_ft_candidates, "No specific preferences")
    check("enrich: failing batch is skipped without crashing", _mock_chat_model_enrich.call_count == 2)
    check("enrich: surviving batch's job still comes through", any(j.title == "Recovered Job" for j in _ft_jobs))
    check("enrich: failed batch contributes zero jobs (not a crash placeholder)", len(_ft_jobs) == 1)

# match.score_jobs(): same contract — one batch failing must not lose the
# jobs scored in other batches.
_ft_score_batch_size = _settings_mod.settings.score_jobs_per_llm_call
_ft_jobs_to_score = [
    _GuardJobItem(title=f"Job {i}", company="Acme", required_skills=["Python"])
    for i in range(_ft_score_batch_size + 1)  # forces exactly 2 batches
]
with patch(
    "hunt_job.steps.match.chat_model",
    side_effect=[
        Exception("proxy_api_error: simulated batch failure"),
        (JobScoreList(scores=[JobScore(index=0, skill_overlap=80, role_fit=80, preference_alignment=80)]), []),
    ],
) as _mock_chat_model_score:
    _ft_scored, _ft_score_usages = _score_jobs(_ft_jobs_to_score, profile, "No specific preferences")
    check("score_jobs: failing batch is skipped without crashing", _mock_chat_model_score.call_count == 2)
    check("score_jobs: surviving batch's score still comes through", len(_ft_scored) == 1)

print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
