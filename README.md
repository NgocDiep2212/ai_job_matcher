# AI Job Matcher Agent

Code-orchestrated pipeline that matches a CV to live job postings. Upload a CV, pick a location, and get a scored report with verified apply links, missing skills, and CV rewrite suggestions.

**Stack:** [LiteLLM](https://litellm.ai) (direct Haiku/Sonnet calls) · [CrewAI](https://crewai.com) (fallback researcher only) · [Streamlit](https://streamlit.io) · [Serper](https://serper.dev)

For design details, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Features

- **6-stage pipeline** — profile → search → verify → enrich → score → improve+report
- **Single-call CV profile** — skills matrix, level, title groups, strengths/gaps (cached by CV hash + prompt version, TTL 30 days)
- **Parallel search** — deterministic `site:` query planner, concurrent Serper requests
- **Code-side link verification** — parallel HTTP checks, no LLM; dead-link cache in SQLite
- **Real-page extraction** — fetch posting HTML, Haiku extracts salary / skills / challenges from page text (batched, Pydantic-validated)
- **Reliable scoring** — LLM emits sub-scores only; match % = `0.40·skill + 0.35·role + 0.25·preference` in code
- **Low-confidence guard** — a job with no extracted skills/company can't be scored as a strong match just because its title matches; it's capped below `HJ_MIN_MATCH_SCORE` and correctly falls to the weak-match path instead of polluting the report
- **JSON-repair retry** — every LLM call that returns structured data (profile/enrich/score/improve) gets one automatic repair retry on malformed JSON instead of crashing the run
- **Template report** — Jinja2 from Pydantic models; apply URLs are never LLM-copied
- **Fallback agent** — Sonnet researcher runs only when too few jobs clear the match bar after scoring
- **Jobs store** — SQLite cross-run URL dedup + dead-link memory
- **Smart CV parse** — PDF text layer + Tesseract OCR for image/Canva PDFs
- **Exact cost tracking** — per-call token usage by real model, broken down per pipeline stage in `outputs/pipeline.log`
- **Proxy support** — Anthropic-compatible proxies; note some proxies don't honor `max_tokens` reliably (see [Common proxy issues](#common-proxy-issues))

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
  ▼
[5] score     — batched Haiku sub-scores (skill / role / preference)
  │             → Match% = 0.40A + 0.35B + 0.25C in code; weak matches filtered
  ├── matched < HJ_MIN_MATCHED_FOR_FALLBACK (5)? → [5b] fallback: Sonnet researcher
  │    finds more URLs → same verify + enrich + score path → re-select top matches
  ▼
[6] improve + report — 1 Haiku call (rewritten bullets · missing skills · executive
  │                     summary · action plan) then Jinja2 template (0 LLM)
  ▼
outputs/report.md + outputs/report.html
```

UI progress groups verify+enrich into one step, so the Streamlit sidebar shows **5 progress steps** for the **6 pipeline stages**.

---

## Project layout

```
hunt_job/
├── src/hunt_job/
│   ├── steps/
│   │   ├── profile.py           # Stage 1 — CV profile (Haiku, cached, v4 prompt)
│   │   ├── search.py            # Stage 2 — query planner + parallel Serper
│   │   ├── verify.py            # Stage 3 — parallel link check + trusted domains
│   │   ├── enrich.py            # Stage 4 — page fetch + batched field extraction
│   │   ├── research_fallback.py # Stage 5b — Sonnet gap-filler agent (only agent, post-score)
│   │   ├── match.py             # Stage 5 — LLM sub-scores, weighted math in code
│   │   ├── improve.py           # Stage 6a — CV tips + report prose
│   │   └── report.py            # Stage 6b — Jinja2 report (0 LLM)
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
│   │   ├── proxy_client.py      # Proxy User-Agent interceptor + throttle (gwai needs this)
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

No `ANTHROPIC_BASE_URL` at all (comment it out) routes straight to `api.anthropic.com` with your own key — worth trying first if a proxy's token/cost numbers ever look off, per [Common proxy issues](#common-proxy-issues).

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

## Measured cost (real runs, not an estimate)

Numbers below are from actual logged runs in `outputs/run_history.jsonl` / `pipeline.log`, one CV, ~16 search queries, ~30 pages enriched, cache miss:

| Version | Tokens | Cost | Time |
|---|---|---|---|
| Old CrewAI 5-agent design | 273,563 | $0.624 | 312.3s |
| Current (code-orchestrated, healthy proxy) | ~55,000–75,000 | **~$0.15–0.20** | **~230–260s** |

That's a real **~75–80% cost / token reduction** vs the old design — cheaper on CV cache hit (profile stage becomes $0). Time savings are much more modest (~15–20%, not an order of magnitude) since enrich (page fetch + batched extraction) and score dominate wall-clock time regardless of architecture.

**Proxy behavior matters more than any code change here.** Two runs with identical code but different Anthropic-compatible proxies varied from ~$0.15 to ~$0.66 and 234s to 960s for the same CV — see [Common proxy issues](#common-proxy-issues). Always sanity-check a new proxy/model pairing with one real run before trusting a cost estimate.

---

## Common proxy issues

| Error | What to do |
|---|---|
| 429 rate limit | Increase `PROXY_MIN_REQUEST_INTERVAL=15` |
| 402 billing | Top up credit on the proxy/reseller dashboard |
| 403 blocked | User-Agent is handled automatically — no change needed |
| `model_not_found` | Run `test_proxy.py` and align `MODEL` / `MODEL_CHEAP` |
| `authentication_error: API key is invalid` | Check `ANTHROPIC_BASE_URL` actually matches where the key was issued — a stray `ANTHROPIC_BASE_URL` already set in your shell/session env silently wins over `.env` unless `load_dotenv(override=True)` is in effect (it is, in `pipeline.py`) |

**Silent `max_tokens` non-compliance (found and worked around, not fully fixed):** some Anthropic-compatible proxies don't honor the `max_tokens` sent in the request — completion can run 3–5× over the requested cap, sometimes via extra "extended thinking" tokens the app never asked for (`finish_reason` stays `'stop'`, not `'length'`, and `reasoning_tokens` shows up in the raw usage payload). This was the single biggest cost/latency driver we found — bigger than any prompt-size optimization. `llm_client.chat()` explicitly sends `"thinking": {"type": "disabled"}` (falls back gracefully if a proxy rejects the param) and logs a `DIAGNOSTIC` line whenever a call still exceeds its cap, so a bad proxy/model pairing is visible in `pipeline.log` on the very first affected call instead of only showing up as an inflated bill. If you see repeated diagnostics, try a different proxy or the official `api.anthropic.com` before assuming the pipeline's prompts need trimming.

---

## Customization

Tunable funnel / scoring knobs live in **`.env`** (`HJ_*`) and `src/hunt_job/settings.py` (defaults + validation). Pipeline logs `config: …` at start of each run.

| Env | Default | Meaning |
|---|---|---|
| `HJ_MAX_QUERIES` | 16 | Serper queries (single shot) |
| `HJ_MAX_CANDIDATES_TO_ENRICH` | 30 | Pages to enrich after title-rank |
| `HJ_TARGET_JOBS` | 10 | Report cap after score |
| `HJ_MIN_MATCHED_FOR_FALLBACK` | 5 | Sonnet only if fewer strong matches |
| `HJ_MIN_MATCH_SCORE` | 50 | Keep jobs at/above this % |
| `HJ_WEAK_FALLBACK_COUNT` | 2 | Jobs kept (with a warning) when nothing clears `HJ_MIN_MATCH_SCORE` |
| `HJ_WEIGHT_SKILL` / `ROLE` / `PREFERENCE` | 0.40 / 0.35 / 0.25 | Must sum to 1.0 |
| `HJ_ENRICH_JOBS_PER_LLM_CALL` | 4 | Postings batched per enrich extraction call — higher amortizes the fixed prompt overhead across fewer calls |
| `HJ_SCORE_JOBS_PER_LLM_CALL` | 6 | Jobs batched per scoring call |

Code entry points:

- `src/hunt_job/settings.py` — all knobs
- `src/hunt_job/steps/match.py` — `compute_match`, `select_top_matches` (auditable math)
- `src/hunt_job/steps/search.py` — boards / regions
- `src/hunt_job/steps/report.py` — Jinja2 template
- Stage prompts live at the top of each file under `steps/` — bump `PROFILE_PROMPT_VERSION` when changing the profile prompt
