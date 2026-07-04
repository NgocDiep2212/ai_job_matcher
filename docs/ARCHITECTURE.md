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
  S4 -.->|only if &lt; 6 jobs| S4b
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

Only stage **4b** (`research_fallback.py`) is still an agent.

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

Constants:

| Constant | Value | Role |
|---|---|---|
| `TARGET_JOBS` | 12 | Cap jobs after enrich |
| `MIN_JOBS_BEFORE_FALLBACK` | 6 | Trigger Sonnet researcher |
| `MAX_CANDIDATES_TO_ENRICH` | 20 | Cap pages fetched / LLM-extracted |
| `MIN_MATCH_SCORE` | 50 | Drop weak matches from report |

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
- Cached under `outputs/cv_cache/profile_<hash>.json` with `PROFILE_PROMPT_VERSION` (currently `v2`).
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

If too few live links remain, the orchestrator runs a **second search round** with extra planned queries.

### Stage 3.5 — Title relevance ranking (`search.rank_by_title_relevance`)

Before spending tokens on enrich:

- Score each candidate’s Serper title/snippet against `title_groups` (primary weighs more).
- Penalize over-senior titles (`Principal`, `Staff`, …) when the profile is junior.
- Keep the top `MAX_CANDIDATES_TO_ENRICH` (20).

This is why a CV titled **AI Automation Engineer** should not be dominated by random Java/Golang backend posts that merely verified successfully.

### Stage 4 — Enrich (`steps/enrich.py`)

1. Fetch job page HTML/text in parallel.
2. Batch candidates into cheap LLM calls that extract structured `JobItem` fields (salary, skills, challenges, category).
3. Attach `link` and `link_verified` **in code** by index — the model never invents URLs.
4. Sort newest-first; keep up to `TARGET_JOBS`.
5. Record jobs in `jobs.db`.

### Stage 4b — Fallback researcher (`steps/research_fallback.py`)

Runs **only if** `len(jobs) < MIN_JOBS_BEFORE_FALLBACK` (6).

- Sonnet agent with Serper tool searches for more postings.
- Results go through the same verify → enrich path.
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
- `−12.5` per hard skill gap
- `−5` per soft mismatch (seniority / work mode)
- Clamped to `[0, 95]`

**Weak-match filter:** jobs below `MIN_MATCH_SCORE` (50) are removed. If *nothing* clears the bar, the best 1–2 are kept with a report warning — never silently present 28% matches as “top jobs”.

### Stage 6 — Improve (`steps/improve.py`)

One cheap LLM call over the profile + matched jobs:

- Rewritten CV bullets
- Missing skills / ATS keywords
- Executive summary
- Action plan

### Stage 7 — Report (`steps/report.py` + `utils/html_report.py`)

- Jinja2 renders Markdown tables from `MatchedJob` / `ImproveSuggestions` (0 LLM).
- `html_report.py` wraps Markdown into styled HTML and injects token/cost metrics.
- Outputs: `outputs/report.md`, `outputs/report.html`.

---

## 6. Supporting systems

### 6.1 LLM client (`utils/llm_client.py`)

- LiteLLM completion with optional `ANTHROPIC_BASE_URL` (reseller proxies).
- Neutral `User-Agent` (some proxies block SDK defaults).
- Throttle: `PROXY_MIN_REQUEST_INTERVAL` between calls (Cloudflare 429 protection).
- Returns `LLMUsage` per call for exact cost accounting (`utils/metrics.py`).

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
  loop Stages 1–7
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
│   │   ├── research_fallback.py # Stage 4b (agent)
│   │   ├── match.py             # Stage 5 + weak filter
│   │   ├── improve.py           # Stage 6
│   │   └── report.py            # Stage 7 (Jinja2)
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
| Primary title in profile | `profile.py` v2 prompt | `title_groups[0]` = real target |
| Primary-heavy queries | `search._next_title` | ~2/3 searches use primary title |
| Title relevance rank | `search.rank_by_title_relevance` | Enrich AI-like titles first |
| Seniority penalty | same | Juniors deprioritize Principal/Staff |
| Min match score | `match.filter_weak_matches` | Drop &lt; 50% unless nothing else exists |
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
