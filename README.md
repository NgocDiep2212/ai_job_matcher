# AI Job Matcher Agent

Code-orchestrated pipeline that matches a CV to live job postings. Upload a CV, pick a location, and get a scored report with verified apply links, missing skills, and CV rewrite suggestions.

**Stack:** [LiteLLM](https://litellm.ai) (direct Haiku/Sonnet calls) · [CrewAI](https://crewai.com) (fallback researcher only) · [Streamlit](https://streamlit.io) · [Serper](https://serper.dev)

For design details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Features

- **7-stage pipeline** — profile → search → verify → enrich → score → improve → report
- **Single-call CV profile** — skills matrix, level, title groups, strengths/gaps (cached by CV hash + prompt version, TTL 30 days)
- **Parallel search** — deterministic `site:` query planner, concurrent Serper requests
- **Code-side link verification** — parallel HTTP checks, no LLM; dead-link cache in SQLite
- **Real-page extraction** — fetch posting HTML, Haiku extracts salary / skills / challenges from page text (batched, Pydantic-validated)
- **Reliable scoring** — LLM emits sub-scores only; match % = `0.40·skill + 0.35·role + 0.25·preference` in code
- **Template report** — Jinja2 from Pydantic models; apply URLs are never LLM-copied
- **Fallback agent** — Sonnet researcher runs only when too few jobs are found
- **Jobs store** — SQLite cross-run URL dedup + dead-link memory
- **Smart CV parse** — PDF text layer + Tesseract OCR for image/Canva PDFs
- **Exact cost tracking** — per-call token usage by real model (not a blended estimate)
- **Proxy support** — Anthropic-compatible proxies (e.g. gwai.cloud)

---

## Inputs

| Input | Description | Default |
|---|---|---|
| `cv_text` | CV content (parsed from PDF or pasted) | — |
| `location` | Job search location | `Ho Chi Minh City, Vietnam` |
| `job_preferences` | Min salary, work mode, company type, exclude keywords | `No specific preferences` |

Job boards are chosen automatically from `location` and the candidate’s domain:

| Region | Boards |
|---|---|
| Vietnam | vietnamworks.com · topcv.vn · glints.com · linkedin.com/jobs · careerbuilder.vn (+ itviec/topdev for tech) |
| Singapore / SEA | linkedin.com/jobs · jobstreet.com · glints.com · mycareersfuture.gov.sg · indeed.com |
| Australia / NZ | seek.com.au · linkedin.com/jobs · indeed.com.au |
| Other / Remote | linkedin.com/jobs · indeed.com · glassdoor.com · remote.co |

---

## Pipeline

```
CV text + location + preferences
  │
  ▼
[1] profile   — 1 Haiku call: skills · level · title groups · strengths/gaps
  │             (cached by CV hash + PROFILE_PROMPT_VERSION → $0 on cache hit)
  ▼
[2] search    — query planner (code) → parallel Serper → URL dedup (+ cross-run store)
  │
  ▼
[3] verify    — parallel HTTP HEAD/GET (code, 0 LLM) · hostname trusted-domain check
  │             · skip known dead links
  ▼
[4] enrich    — parallel page fetch → batched Haiku field extraction (EnrichedJobList)
  │             (links attached by index in code — LLM never copies URLs)
  ├── < 8 jobs? → [4b] fallback: Sonnet researcher finds more URLs (then verify + enrich)
  ▼
[5] score     — batched Haiku sub-scores (skill / role / preference)
  │             → Match% = 0.40A + 0.35B + 0.25C in code; weak matches filtered
  ▼
[6] improve   — 1 Haiku call: rewritten bullets · missing skills · executive summary · action plan
  │
  ▼
[7] report    — Jinja2 template (0 LLM) → outputs/report.md + outputs/report.html
```

UI progress groups verify+enrich into one step, so the Streamlit sidebar shows **5 progress steps** for the **7 pipeline stages**.

---

## Project layout

```
hunt_job/
├── src/hunt_job/
│   ├── steps/
│   │   ├── profile.py           # Stage 1 — CV profile (Haiku, cached, v3 prompt)
│   │   ├── search.py            # Stage 2 — query planner + parallel Serper
│   │   ├── verify.py            # Stage 3 — parallel link check + trusted domains
│   │   ├── enrich.py            # Stage 4 — page fetch + batched field extraction
│   │   ├── research_fallback.py # Stage 4b — Sonnet gap-filler agent (only agent)
│   │   ├── match.py             # Stage 5 — LLM sub-scores, weighted math in code
│   │   ├── improve.py           # Stage 6 — CV tips + report prose
│   │   └── report.py            # Stage 7 — Jinja2 report (0 LLM)
│   ├── tools/
│   │   └── job_tools.py         # Serper search tool (fallback agent)
│   ├── utils/
│   │   ├── llm_client.py        # LiteLLM helper: proxy throttle + usage tracking
│   │   ├── cv_cache.py          # Versioned + TTL cache by CV hash
│   │   ├── jobs_store.py        # SQLite: cross-run dedup + dead-link cache
│   │   ├── cv_parser.py         # PDF text layer + OCR fallback
│   │   ├── cv_generator.py      # Suggested CV DOCX (safe write via temp file)
│   │   ├── html_report.py       # HTML report shell + pipeline sidebar widget
│   │   ├── pipeline_tracker.py  # Pipeline status for Streamlit
│   │   ├── metrics.py           # Exact per-call token + cost accounting
│   │   ├── api_errors.py        # Proxy quota / rate-limit user messages
│   │   ├── proxy_client.py      # gwai User-Agent interceptor + throttle
│   │   └── json_parse.py        # Strip ```json fences, validate Pydantic models
│   ├── pipeline.py              # Orchestrator: runs stages in order
│   ├── schemas.py               # CVProfile · JobItem · EnrichedJobList · JobScore · …
│   └── main.py                  # CLI entry: run(cv_path, location)
├── streamlit_app.py             # Main UI
├── scripts/
│   ├── benchmark.py             # N runs + cost/token charts
│   ├── smoke_test.py            # Offline checks (no API calls)
│   └── html_to_cv_pdf.py        # HTML CV → PDF (Playwright)
├── docs/
│   └── ARCHITECTURE.md          # System design
├── outputs/                     # Reports, jobs.db, cv_cache — gitignored
├── .env                         # API keys — gitignored
└── .env.example                 # Template
```

---

## Requirements

| Component | Version |
|---|---|
| Python | >=3.10, <3.14 |
| uv | latest |
| Tesseract OCR | optional — only for image / Canva PDFs |

---

## Setup

```bash
# 1. Install uv
pip install uv

# 2. Enter the project directory
cd hunt_job

# 3. Install dependencies
uv sync

# 4. Create .env from the template
copy .env.example .env   # Windows
# cp .env.example .env   # macOS / Linux
```

**Tesseract (Windows) — only for image / Canva PDFs:**

```powershell
winget install UB-Mannheim.TesseractOCR
```

---

## `.env` configuration

```env
# LLM models
MODEL=anthropic/claude-sonnet-4-6
MODEL_CHEAP=anthropic/claude-haiku-4-5

# API keys
ANTHROPIC_API_KEY=sk-ant-xxxxxxxxxxxx
SERPER_API_KEY=xxxxxxxxxxxx

# Proxy (uncomment when using an Anthropic-compatible proxy)
# ANTHROPIC_BASE_URL=https://1gw.gwai.cloud
# PROXY_MIN_REQUEST_INTERVAL=12
# ANTHROPIC_MAX_RETRIES=6

# Cache / store (optional)
# CV_CACHE_TTL_DAYS=30
# DEAD_LINK_TTL_DAYS=7

# Tesseract (uncomment if not on PATH)
# TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
```

- Anthropic key: https://console.anthropic.com
- Serper key: https://serper.dev (free tier: 2,500 queries/month)

If the proxy does not expose Haiku, set both `MODEL` and `MODEL_CHEAP` to a model listed by `uv run python test_proxy.py`.

---

## Run

### Streamlit UI

```bash
uv run streamlit run streamlit_app.py
```

Open `http://localhost:8501` → upload a CV (PDF) or paste text → set location → **Run AI Agent**.

### CLI

```bash
uv run python -m hunt_job.main
```

Or with a CV path (see `hunt_job.main:run`).

### Smoke test (offline, no API cost)

```bash
uv run python scripts/smoke_test.py
```

### Benchmark

```bash
uv run python scripts/benchmark.py --runs 3
```

### HTML CV → PDF

```bash
uv run python scripts/html_to_cv_pdf.py <file.html> outputs/cv.pdf
```

---

## Output

| File | Contents |
|---|---|
| `outputs/report.html` | Full HTML report |
| `outputs/report.md` | Markdown report source |
| `outputs/my_cv_updated.docx` | Suggested CV after improvements |
| `outputs/run_history.jsonl` | Per-run token / cost history |
| `outputs/pipeline.log` | Stage logs for the latest run (dev; not shown in UI) |
| `outputs/jobs.db` | SQLite: seen jobs + dead links |
| `outputs/cv_cache/` | Cached CV profiles by hash |

---

## Estimated cost

| Model | Stage | Est. / run |
|---|---|---|
| Claude Haiku | profile + enrich + score + improve | ~$0.005–0.015 |
| Claude Sonnet | fallback researcher (only when short on jobs) | $0 or ~$0.02–0.04 |
| **Total** | | **~$0.01–0.05** (cheaper on CV cache hit) |

Compared with the old 5-agent design (~$0.05–0.10/run): link verification and report rendering no longer use an LLM, and Sonnet runs only when needed.

---

## Common proxy errors (gwai.cloud)

| Error | What to do |
|---|---|
| 429 rate limit | Increase `PROXY_MIN_REQUEST_INTERVAL=15` |
| 402 billing | Top up credit on the gwai dashboard |
| 403 blocked | User-Agent is handled automatically — no change needed |
| `model_not_found` | Run `test_proxy.py` and align `MODEL` / `MODEL_CHEAP` |

---

## Customization

- `src/hunt_job/steps/search.py` — boards, regions, query count
- `src/hunt_job/steps/verify.py` — trusted domains
- `src/hunt_job/steps/match.py` — score weights (`0.40` / `0.35` / `0.25`) and `MIN_MATCH_SCORE`
- `src/hunt_job/steps/report.py` — Jinja2 report template
- Stage prompts live at the top of each file under `steps/` — when you change a cached prompt, bump `PROFILE_PROMPT_VERSION` (or the relevant version constant) so old cache entries are ignored
