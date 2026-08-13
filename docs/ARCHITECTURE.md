# hunt_job — System Architecture

This document explains **how the AI Job Matcher works**: the pipeline stages, data flow, design choices (code vs LLM), and how relevance is kept under control.

For setup and usage, see [README.md](../README.md).

---

## 1. What the system does

**Input:** CV text (or PDF), location, optional job preferences.

**Output:** An HTML/Markdown report of live, relevant job postings with match scores, missing skills, CV rewrite suggestions, and an apply action plan.

**Core idea:** Most work is **deterministic code**. LLMs are used only where judgment is needed (profile extraction, field extraction, sub-scores, prose). Arithmetic, search planning, link checks, and report rendering never go through an LLM — so links stay exact and costs stay low.

---

## 2. High-level architecture

```mermaid
flowchart TB
  subgraph entrances [Entry points]
    UI[streamlit_app.py]
    CLI[main.py]
  end

  subgraph core [Core]
    P[pipeline.py<br/>orchestrator]
  end

  subgraph steps [Pipeline steps]
    S1[profile.py]
    S2[search.py]
    S3[verify.py]
    S4[enrich.py]
    S4b[research_fallback.py]
    S5[match.py]
    S6[improve.py]
    S7[report.py]
  end

  subgraph external [External services]
    LLM[LiteLLM → Anthropic / proxy]
    Serper[Serper.dev Google Search]
    Boards[Job board HTTP pages]
  end

  subgraph storage [Local storage]
    Cache[cv_cache/]
    DB[(jobs.db SQLite)]
    Out[outputs/report.*]
  end

  UI --> P
  CLI --> P
  P --> S1 & S2 & S3 & S4 & S5 & S6 & S7
  S5 -.->|only if matched &lt; 5| S4b
  S1 --> LLM
  S1 --> Cache
  S2 --> Serper
  S3 --> Boards
  S3 --> DB
  S4 --> Boards
  S4 --> LLM
  S4b --> LLM
  S4b --> Serper
  S5 --> LLM
  S6 --> LLM
  S7 --> Out
  S4 --> DB
```

| Layer | Responsibility |
|---|---|
| **Entry** | Streamlit UI or CLI parses CV, calls `run_pipeline` |
| **Orchestrator** | `pipeline.py` runs stages in order, logs progress, collects token usage |
| **Steps** | One module per stage; pure functions where possible |
| **Utils** | LLM client, cache, SQLite store, metrics, HTML wrapper |
| **Schemas** | Pydantic models (`CVProfile`, `JobItem`, `MatchedJob`, …) as the contract between stages |

---

## 3. Design principles

### 3.1 Code-orchestrated, not agent-orchestrated

The previous design used a multi-agent CrewAI crew (planner, researcher, matcher, improver, reporter). That was expensive, slow, and let LLMs rewrite URLs incorrectly.

**Current design:**

| Work | Who does it | Why |
|---|---|---|
| Query planning | Code | Titles × platforms is deterministic |
| Search | Serper (parallel) | No LLM needed |
| Link verification | Code (HTTP) | Fast, free, reliable |
| Dead-link memory | SQLite | Avoid re-checking known 404s |
| CV profile | Cheap LLM (cached) | Needs language understanding |
| Page field extraction | Cheap LLM (batched) | Needs reading job pages |
| Match **math** | Code | LLMs are bad calculators |
| Match **judgment** (sub-scores) | Cheap LLM | Needs semantic comparison |
| Report tables | Jinja2 | Links must be byte-exact |
| Gap-fill research | Sonnet agent | **Only** when too few jobs |

Only stage **5b** (`research_fallback.py`, triggered after scoring) is still an agent.

### 3.2 Two model tiers

| Env var | Role | Typical use |
|---|---|---|
| `MODEL_CHEAP` | Extraction / scoring / improve | Profile, enrich, match, improve |
| `MODEL` | Smart / fallback | Sonnet researcher when needed |

Both go through `utils/llm_client.py` (LiteLLM + optional proxy throttle).

### 3.3 Trust boundaries

- **URLs** are never copied by an LLM into the report. Enrich attaches links by candidate index in code.
- **Trusted domains** are checked by hostname (not substring), so `linkedin.com.evil.xyz` is rejected.
- **Broken links** are dropped; only confirmed-live (2xx/3xx) trusted URLs proceed.

---

## 4. End-to-end data flow

```mermaid
flowchart LR
  CV[CV text] --> Profile[CVProfile]
  Profile --> Queries[site: queries]
  Queries --> Candidates[SearchCandidate list]
  Candidates --> Live[Verified candidates]
  Live --> Ranked[Title-relevance ranked]
  Ranked --> Jobs[JobItem list]
  Jobs --> Scored[MatchedJob list]
  Scored --> Filtered[match ≥ 50%]
  Filtered --> Improve[ImproveSuggestions]
  Filtered --> Report[report.md / report.html]
  Improve --> Report
```

### Key types (`schemas.py`)

| Type | Meaning |
|---|---|
| `CVProfile` | Domain, level, `title_groups`, skills matrix, strengths/gaps |
| `SearchCandidate` | URL + Serper title/snippet (pre-enrich) |
| `JobItem` | Structured posting: title, company, salary, skills, link, … |
| `JobScore` | LLM sub-scores only (skill / role / preference / gaps) |
| `MatchedJob` | `JobItem` + computed `match_score` + `apply_probability` |
| `ImproveSuggestions` | Rewritten bullets, missing skills, executive summary, action plan |

---

## 5. Pipeline stages (step by step)

Orchestrator: `src/hunt_job/pipeline.py` → `run_pipeline(cv_text, location, job_preferences)`.

Constants (env-overridable via `HJ_*` — see `settings.py`):

| Knob | Default | Role |
|---|---|---|
| `HJ_MAX_QUERIES` | 16 | Single-shot Serper query count |
| `HJ_MAX_CANDIDATES_TO_ENRICH` | 30 | Cap pages after title-relevance rank |
| `HJ_TARGET_JOBS` | 10 | Report cap after `select_top_matches` |
| `HJ_MIN_MATCHED_FOR_FALLBACK` | 5 | Trigger one Sonnet fallback if strong matches &lt; this |
| `HJ_MIN_MATCH_SCORE` | 50 | Drop weak matches from report |
| `HJ_WEAK_FALLBACK_COUNT` | 2 | Jobs kept (with a warning) when nothing clears `HJ_MIN_MATCH_SCORE` |
| `HJ_ENRICH_JOBS_PER_LLM_CALL` | 4 | Postings batched per enrich extraction call |
| `HJ_SCORE_JOBS_PER_LLM_CALL` | 6 | Jobs batched per scoring call |

Funnel: search (single shot) → verify → enrich → score all → `select_top_matches` → (optional Sonnet, only if matched &lt; `HJ_MIN_MATCHED_FOR_FALLBACK`) → improve + report. No search round-2.

### Stage 1 — Profile (`steps/profile.py`)

```mermaid
flowchart TD
  A[CV text] --> B{Cache hit?<br/>hash + prompt version}
  B -->|yes| C[Return CVProfile<br/>0 LLM cost]
  B -->|no| D[Haiku: extract JSON]
  D --> E[Validate as CVProfile]
  E --> F[Save cache]
  F --> C
```

- One cheap LLM call produces domain, experience level, **title_groups**, skills, strengths, gaps.
- Cached under `outputs/cv_cache/profile_<hash>.json` with `PROFILE_PROMPT_VERSION` (currently `v4`).
- Changing the prompt version invalidates old caches automatically.
- **title_groups[0]** is the primary target title (e.g. `AI Automation Engineer`). Secondary titles must be close lateral moves, not broad umbrellas like bare `Backend Developer`.

### Stage 2 — Search (`steps/search.py`)

1. **Plan queries (code):** for each slot, pick a platform (`site:itviec.com`, …) and a title.
2. **Primary-title priority:** titles follow a stable stream — primary, primary, secondary, repeat (~2/3 primary). This prevents broad secondary titles from flooding results.
3. **Run Serper in parallel** (`ThreadPoolExecutor`).
4. **Dedup** by URL; drop listing/search index pages (`/jobs/search`, `?page=`, …).
5. Flag URLs already seen in `jobs.db` (cross-run awareness).

Example query shape:

```text
site:itviec.com "AI Automation Engineer" Ho Chi Minh City, Vietnam
```

Platforms depend on **location region** (Vietnam / Singapore / SEA / Australia / global) plus domain hints (tech → itviec, topdev).

### Stage 3 — Verify (`steps/verify.py`)

- Parallel HTTP checks (no LLM).
- Keep only links that are **valid** (2xx/3xx) and on a **trusted** job-board hostname.
- Confirmed dead (404/410) → cached in SQLite so future runs skip them.
- Rate-limit / bot walls (403, connection errors) are **not** cached as dead (retry next run).

Search is single-shot — there is no second search round if too few live links remain. The only recall safety-net is the post-score Sonnet fallback (Stage 5b), which only triggers on too few *matched* jobs, not too few live links.

### Stage 3.5 — Title relevance ranking (`search.rank_by_title_relevance`)

Before spending tokens on enrich:

- Score each candidate’s Serper title/snippet against `title_groups` (primary weighs more).
- Penalize over-senior titles (`Principal`, `Staff`, …) when the profile is junior.
- Keep the top `HJ_MAX_CANDIDATES_TO_ENRICH` (30).

This is why a CV titled **AI Automation Engineer** should not be dominated by random Java/Golang backend posts that merely verified successfully.

### Stage 4 — Enrich (`steps/enrich.py`)

1. Fetch job page HTML/text in parallel (page text truncated to `PAGE_TEXT_LIMIT` chars, currently 3500).
2. Batch candidates into cheap LLM calls that extract structured `JobItem` fields (salary, skills, challenges, category) — one automatic JSON-repair retry on malformed output before the batch is skipped.
3. Attach `link` and `link_verified` **in code** by index — the model never invents URLs.
4. Record jobs in `jobs.db`.

**All** extracted jobs proceed to scoring — there is no sort/cap to `TARGET_JOBS` at this stage; capping happens later in `select_top_matches` (Stage 5).

### Stage 5b — Fallback researcher (`steps/research_fallback.py`)

Runs **only if**, after scoring, `len(matched) < HJ_MIN_MATCHED_FOR_FALLBACK` (5) — i.e. too few jobs *cleared the match bar*, not too few jobs were found or enriched.

- Sonnet agent with Serper tool searches for more postings.
- Results go through the same verify → enrich → score path, then matches are re-selected.
- Avoids paying for an agent on every run.

### Stage 5 — Score (`steps/match.py`)

```mermaid
flowchart TD
  J[JobItem batch] --> L[Haiku: sub-scores only]
  L --> M[skill_overlap, role_fit,<br/>preference_alignment,<br/>hard_skill_gaps, …]
  M --> C[Code: weighted match]
  C --> F{match_score ≥ 50?}
  F -->|yes| Keep[Include in report]
  F -->|no| Drop[Drop]
  Drop --> W{Any strong matches?}
  W -->|no| FB[Keep top 2 weak<br/>+ warning note]
```

**Weighted match (code):**

```text
match_score = 0.40 × skill_overlap
            + 0.35 × role_fit
            + 0.25 × preference_alignment
```

**Apply probability (code):** starts from `match_score`, then:

- `+5` if salary clearly above expectation
- `−10` per hard skill gap
- `−5` per soft mismatch (seniority / work mode)
- Clamped to `[0, 95]`

**Low-confidence guard (`score_jobs`):** if a job's `required_skills` and `company` are both empty (enrich found nothing beyond the search title — usually a blocked page), `match_score`/`apply_probability` are hard-capped below `HJ_MIN_MATCH_SCORE`, regardless of how well the title matches. Without this, a title-only role_fit could push a data-free posting past the strong-match bar and it would misleadingly look like a confident 70%+ match in the report.

**Weak-match filter (`select_top_matches`):** jobs below `HJ_MIN_MATCH_SCORE` (50) are removed. If *nothing* clears the bar, the best `HJ_WEAK_FALLBACK_COUNT` (2) are kept with a report warning — never silently present 28% matches as “top jobs”.

### Stage 6a — Improve (`steps/improve.py`)

One cheap LLM call over the profile + matched jobs:

- Rewritten CV bullets
- Missing skills / ATS keywords
- Executive summary
- Action plan

### Stage 6b — Report (`steps/report.py` + `utils/html_report.py`)

- Jinja2 renders Markdown tables from `MatchedJob` / `ImproveSuggestions` (0 LLM).
- `html_report.py` wraps Markdown into styled HTML and injects token/cost metrics.
- Outputs: `outputs/report.md`, `outputs/report.html`.

---

## 6. Supporting systems

### 6.1 LLM client (`utils/llm_client.py`)

- LiteLLM completion with optional `ANTHROPIC_BASE_URL` (reseller proxies).
- Neutral `User-Agent` (some proxies block SDK defaults).
- Throttle: `PROXY_MIN_REQUEST_INTERVAL` between calls (Cloudflare 429 protection).
- Returns `LLMUsage` per call for exact cost accounting (`utils/metrics.py`), tagged with a `stage` name — `pipeline.py` aggregates and logs a token breakdown per stage at the end of every run.
- Explicitly sends `"thinking": {"type": "disabled"}` on every call (with a graceful retry-without-it if a proxy rejects the param). **Why:** some Anthropic-compatible proxies don't honor `max_tokens` — completion can run 3–5× over the requested cap via unrequested "extended thinking" tokens (`finish_reason` stays `'stop'`, not `'length'`). This was the single biggest cost/latency driver found in practice, bigger than any prompt-size change. `chat()` logs a `DIAGNOSTIC` line whenever a call still exceeds its cap, so a bad proxy/model pairing is visible in `pipeline.log` immediately instead of only showing up as an inflated bill — see the README's [Common proxy issues](../README.md#common-proxy-issues).
- `chat_model()` gives every structured call (profile/enrich/score/improve) one automatic JSON-repair retry on malformed output, so a single bad response degrades to a retry instead of crashing the whole run.

### 6.2 CV cache (`utils/cv_cache.py`)

- Keyed by content hash + **prompt version**.
- TTL (default 30 days).
- Profile stage is the main consumer; cache hits cost $0.

### 6.3 Jobs store (`utils/jobs_store.py`)

SQLite at `outputs/jobs.db`:

- Remember URLs seen across runs
- Cache confirmed-dead links
- Avoid re-enriching known postings unnecessarily

### 6.4 CV parser (`utils/cv_parser.py`)

- PDF text layer first
- OCR (Tesseract) fallback for image/Canva PDFs
- `validate_cv_text` aborts early if the CV is empty/garbage (saves quota)

### 6.5 Error handling (`utils/api_errors.py`)

Detects proxy/quota failures (`cost_limit_exceeded`, `model_not_found`) and surfaces friendly messages instead of endless LiteLLM retries.

---

## 7. Entry points and UI

```mermaid
sequenceDiagram
  participant User
  participant Streamlit as streamlit_app.py
  participant Pipe as pipeline.run_pipeline
  participant Steps as steps/*
  participant Out as outputs/

  User->>Streamlit: Upload CV + location
  Streamlit->>Streamlit: parse_cv / validate
  Streamlit->>Pipe: run_pipeline(...)
  loop Stages 1–6
    Pipe->>Steps: stage function
    Steps-->>Pipe: data + LLMUsage
    Pipe->>Streamlit: pipeline status (sidebar)
  end
  Pipe-->>Streamlit: PipelineResult
  Streamlit->>Out: report.html + metrics
  Streamlit-->>User: Show report
```

| Entry | Path |
|---|---|
| Web UI | `streamlit_app.py` |
| CLI | `python -m hunt_job.main` / `main.run(cv_path=...)` |
| Offline checks | `scripts/smoke_test.py` (no network/LLM) |
| Cost benchmark | `scripts/benchmark.py` |

---

## 8. Directory map

```text
hunt_job/
├── src/hunt_job/
│   ├── pipeline.py              # Orchestrator
│   ├── schemas.py               # Shared Pydantic contracts
│   ├── main.py                  # CLI entry
│   ├── steps/
│   │   ├── profile.py           # Stage 1
│   │   ├── search.py            # Stage 2 + title relevance
│   │   ├── verify.py            # Stage 3
│   │   ├── enrich.py            # Stage 4
│   │   ├── research_fallback.py # Stage 5b (agent, post-score)
│   │   ├── match.py             # Stage 5 + weak filter
│   │   ├── improve.py           # Stage 6a
│   │   └── report.py            # Stage 6b (Jinja2)
│   ├── tools/job_tools.py       # Serper tool for fallback agent
│   └── utils/                   # llm_client, cache, store, metrics, …
├── streamlit_app.py
├── scripts/smoke_test.py
├── docs/ARCHITECTURE.md         # This file
├── outputs/                     # Reports, jobs.db, cv_cache
└── .env                         # Keys (not committed)
```

---

## 9. Relevance controls (why results stay on-title)

A past failure mode: CV = **AI Automation Engineer**, report = Java/Golang Backend jobs at 28–44% match.

| Control | Where | Effect |
|---|---|---|
| Primary title in profile | `profile.py` v4 prompt | `title_groups[0]` = real target |
| Primary-heavy queries | `search._next_title` | ~2/3 searches use primary title |
| Title relevance rank | `search.rank_by_title_relevance` | Enrich AI-like titles first |
| Seniority penalty | same | Juniors deprioritize Principal/Staff |
| Low-confidence guard | `match.score_jobs` | No skills/company extracted ⇒ capped below min score, can't fake a strong match |
| Min match score | `match.select_top_matches` | Drop &lt; 50% unless nothing else exists |
| Report warning | `pipeline.py` | Explicit note when only weak matches remain |

---

## 10. Cost and performance model

Rough cost drivers (per run, cache miss):

| Stage | LLM? | Notes |
|---|---|---|
| Profile | 1 cheap call | $0 on cache hit |
| Search | No | Serper only |
| Verify | No | HTTP only |
| Enrich | Batched cheap calls | Dominates tokens if many pages |
| Fallback | Smart agent | Rare |
| Score | Batched cheap calls | ~1 call per 6 jobs |
| Improve | 1 cheap call | Prose |
| Report | No | Jinja2 |

Proxy users should set `PROXY_MIN_REQUEST_INTERVAL` and ensure `MODEL` / `MODEL_CHEAP` are **routable** on their key (listed ≠ available channel). Use `test_proxy.py` to probe.

**Proxy choice affects cost/latency more than any of the above.** Real logged runs on the same CV ranged from ~$0.15/230s (healthy proxy) to ~$0.66/960s (proxy silently ignoring `max_tokens`, forcing extra JSON-repair retries) — see [6.1 LLM client](#61-llm-client-utilsllm_clientpy) and the README's [Measured cost](../README.md#measured-cost-real-runs-not-an-estimate) section for real numbers instead of estimates.

---

## 11. Mental model (one paragraph)

Think of `hunt_job` as a **funnel**: CV → structured profile → many search hits → only live trusted URLs → only title-relevant pages → structured jobs → scored matches → only decent scores → template report. LLMs sit at the judgment points; code owns planning, verification, math, and rendering. That split is the architecture.

---

## 12. Quick reference — “where do I change X?”

| Goal | File |
|---|---|
| Add a pipeline stage | `pipeline.py` + new `steps/*.py` |
| Change search platforms | `steps/search.py` (`_REGION_PLATFORMS`) |
| Change match weights / min score | `steps/match.py` |
| Change profile fields / prompt | `steps/profile.py` (bump `PROFILE_PROMPT_VERSION`) |
| Change report layout | `steps/report.py` (Jinja2) or `utils/html_report.py` |
| Change models / proxy | `.env` + `utils/llm_client.py` |
| Add trusted job board | `steps/verify.py` |
| Offline regression | `scripts/smoke_test.py` |
