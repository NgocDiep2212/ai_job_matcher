# Pipeline Flow — Job Match

End-to-end path from CV input to `outputs/report.md`.  
Knobs live in `.env` (`HJ_*`) / `src/hunt_job/settings.py`. Runtime log: `outputs/pipeline.log`.

## Overview

```mermaid
flowchart TD
  start[CV + location + preferences] --> cfg[Load HJ_* settings]
  cfg --> s1[1 Profile — Haiku cached]
  s1 --> s2[2 Search — Serper]
  s2 --> s3[3 Verify — HTTP]
  s3 --> rank[Title-relevance rank]
  rank --> s4[4 Enrich — fetch + Haiku]
  s4 --> s5[5 Score — Haiku + code math]
  s5 --> select[select_top_matches]
  select -->|matched less than MIN_MATCHED_FOR_FALLBACK| fb[Sonnet fallback once]
  fb --> select
  select -->|enough strong matches| s6[6 Improve + Jinja report]
  s6 --> out[report.md / report.html]
```

**Design rule:** over-provision search/enrich → score everything → keep strong matches → call Sonnet **only** when strong matches are scarce.

---

## Inputs & outputs

| | |
|---|---|
| **In** | CV text, location (e.g. `Ho Chi Minh City, Vietnam`), job preferences |
| **Out** | `outputs/report.md`, optional HTML, metrics; progress in `outputs/pipeline.log` |
| **Store** | `jobs.db` (seen URLs), `outputs/cv_cache/` (profile by CV hash) |

---

## Stage 0 — Boot

1. `load_dotenv()` → `reload_settings()` reads `HJ_*`.
2. Validate CV (enough extractable text).
3. Log one line: `config: queries=… enrich≤… target=… min_match=…`.

Default funnel knobs:

| Env | Default | Meaning |
|---|---|---|
| `HJ_MAX_QUERIES` | 16 | Serper queries (single shot) |
| `HJ_RESULTS_PER_QUERY` | 10 | Results per query |
| `HJ_MAX_CANDIDATES_TO_ENRICH` | 30 | Pages after title-rank |
| `HJ_TARGET_JOBS` | 10 | Max jobs in report |
| `HJ_MIN_MATCH_SCORE` | 50 | Keep only match% ≥ this |
| `HJ_MIN_MATCHED_FOR_FALLBACK` | 5 | Sonnet if fewer strong matches |
| `HJ_WEIGHT_SKILL` / `ROLE` / `PREFERENCE` | 0.40 / 0.35 / 0.25 | Must sum to 1.0 |

---

## Stage 1 — Profile (`steps/profile.py`)

| | |
|---|---|
| **Who** | Haiku (or cache hit → 0 LLM) |
| **Does** | Extract domain, experience level, `title_groups`, skills, strengths, gaps |
| **Cache** | `outputs/cv_cache/profile_<hash>.json` + `PROFILE_PROMPT_VERSION` |

`title_groups[0]` is the primary search title. Titles should be short market titles (no niche parentheticals).

---

## Stage 2 — Search (`steps/search.py`)

| | |
|---|---|
| **Who** | Code plans queries; Serper runs them in parallel |
| **Does** | Build up to `HJ_MAX_QUERIES` of `site:<board> <title/keywords> <location>` |
| **Also** | Dedup by URL; mark `seen_before` (**does not drop** seen jobs) |

Complex titles (parentheses / `&` / long phrases) use **keyword mode** (unquoted) so boards can match. Short clean titles may stay quoted on general boards; itviec/topdev always use keywords.

---

## Stage 3 — Verify (`steps/verify.py`)

| | |
|---|---|
| **Who** | Parallel HTTP (no LLM) |
| **Keeps** | Live links on trusted job boards |
| **Drops** | 404/410, untrusted hosts, connection failures |

Then **title-relevance rank** against profile titles (with seniority penalties), and take the top `HJ_MAX_CANDIDATES_TO_ENRICH`.

---

## Stage 4 — Enrich (`steps/enrich.py`)

| | |
|---|---|
| **Who** | Parallel page GET + batched Haiku |
| **Extracts** | Title, company, salary, benefits, required_skills, challenges, open/closed |
| **Rule** | Apply link = original search URL (never LLM-copied) |

Soft blocks (login walls) can still keep a job open; clearly closed postings are dropped. Skills must be concrete tools/tech, not generic words like “AI” / “Engineering”.

Open jobs are recorded in `jobs.db`.

---

## Stage 5 — Score & select (`steps/match.py`)

### 5a. LLM judges (Haiku)

Per job: `skill_overlap`, `role_fit`, `preference_alignment`, gaps, `matched_skills`, reasons — **no final % from the model**.

### 5b. Code computes

```text
match% = round(w_skill×skill + w_role×role + w_pref×pref)   # each 0–100
prob%  = match
       + 5  if salary_above_expectation
       − 10 × hard_skill_gaps
       − 5  × soft_mismatches
prob%  = clamp(prob, 0, 95)
```

### 5c. `select_top_matches`

1. Keep jobs with `match% ≥ HJ_MIN_MATCH_SCORE`
2. Sort by `match_score` descending
3. Cap to `HJ_TARGET_JOBS`
4. If **no** job clears the bar → keep best `HJ_WEAK_FALLBACK_COUNT` and flag a weak-match warning

Log lines like `dropped: '…' score=42 reason=…` and  
`scored=N kept_strong=K dropped=D returned=R`.

### 5d. Sonnet fallback (optional, once)

Only if `len(matched) < HJ_MIN_MATCHED_FOR_FALLBACK`:

1. Sonnet agent searches for more candidates (excludes URLs already kept)
2. Same verify → enrich → score path
3. Merge scores → `select_top_matches` again

`HJ_TARGET_JOBS` is an **aspiration** (report cap), not a hard SLA — the system does not force-fill 10 weak jobs.

---

## Stage 6 — Improve + report

| Step | Who | Output |
|---|---|---|
| CV tips | Haiku | Rewritten bullets, quick wins, action plan, executive summary |
| Report | Jinja2 (`steps/report.py`) | Markdown tables; empty salary/company → `—` |

No LLM in the template — links stay byte-exact.

---

## Who does what

| Concern | Owner |
|---|---|
| Query plan, dedup, title rank, score math, filters | Code |
| Google job search | Serper |
| Link liveness | HTTP |
| Profile / JD extract / match judgment / CV tips | Haiku |
| Gap-fill when too few strong matches | Sonnet |
| Final markdown | Jinja2 |

---

## Example funnel (from a real `pipeline.log`)

```text
config: queries=16 enrich≤30 target=10 min_match=50% fallback_if_matched<5
profile (cache hit)
16 Serper searches → 63 unique candidates (24 seen before)
verify → 46 live trusted
enrich top 30 → 19 open jobs
score 19 → kept_strong=8 dropped=11 returned=8
matched 8 ≥ 5 → no Sonnet fallback
report → 8 matched jobs
```

Jobs dropped at score were mostly wrong domain/seniority (DevOps, Data Eng, SRE, CV, sales, …) — expected behavior of the 50% filter.

---

## Related files

| File | Role |
|---|---|
| `src/hunt_job/pipeline.py` | Orchestration |
| `src/hunt_job/settings.py` | All `HJ_*` knobs |
| `src/hunt_job/steps/*.py` | Stages |
| `docs/ARCHITECTURE.md` | Deeper architecture notes |
| `outputs/pipeline.log` | Per-run timeline |
