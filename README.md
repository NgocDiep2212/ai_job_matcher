# AI Job Matcher Agent

Pipeline AI tự động tìm việc phù hợp với CV. Upload CV + chọn địa điểm → phân tích CV, tìm việc song song, xác minh link, chấm điểm, gợi ý tối ưu CV, xuất báo cáo HTML.

Kiến trúc: **code-orchestrated pipeline** — 1 agent (fallback) + các lệnh gọi Haiku trực tiếp + code thuần. Xây dựng trên [LiteLLM](https://litellm.ai) / [CrewAI](https://crewai.com) (fallback agent) + [Streamlit](https://streamlit.io).

---

## Tính năng

- **Pipeline 7 giai đoạn** — profile → search → verify → enrich → score → improve → report
- **Tự phân tích CV** — 1 lệnh Haiku duy nhất trích skills matrix, cấp bậc, nhóm job title (cache theo CV hash + prompt version, TTL 30 ngày)
- **Tìm kiếm song song** — query planner deterministic tạo site: queries, chạy Serper đồng thời
- **Xác minh link bằng code** — HTTP song song, không tốn LLM; cache dead-link qua SQLite
- **Trích xuất từ trang thật** — fetch trang job posting, Haiku trích salary / skills / challenges từ nội dung thật (không bịa từ snippet)
- **Chấm điểm tin cậy** — LLM chỉ đưa sub-scores; công thức 0.40/0.35/0.25 và apply probability tính bằng code
- **Báo cáo template** — Jinja2 render từ Pydantic models; link không bao giờ bị LLM chép sai
- **Fallback agent** — Sonnet researcher chỉ chạy khi tìm được quá ít job
- **Jobs store** — SQLite dedup giữa các lần chạy + cache link chết
- **Parse CV thông minh** — PDF có text layer + OCR fallback (Tesseract) cho PDF ảnh/Canva
- **Chi phí chính xác** — token đếm theo từng call + model thật (không còn ước lượng blended)
- **Hỗ trợ proxy** — tương thích gwai.cloud (Anthropic-compatible)

---

## Inputs

| Input | Mô tả | Mặc định |
|---|---|---|
| `cv_text` | Nội dung CV (parse từ PDF hoặc dán thủ công) | — |
| `location` | Địa điểm tìm việc | `Ho Chi Minh City, Vietnam` |
| `job_preferences` | Lương tối thiểu, work mode, loại công ty, từ khoá loại trừ | `No specific preferences` |

Platform tìm kiếm được chọn tự động theo `location` + domain của ứng viên:

| Khu vực | Nền tảng |
|---|---|
| Vietnam | vietnamworks.com · topcv.vn · glints.com · linkedin.com/jobs · careerbuilder.vn (+ itviec/topdev cho tech) |
| Singapore / SEA | linkedin.com/jobs · jobstreet.com · glints.com · mycareersfuture.gov.sg · indeed.com |
| Australia / NZ | seek.com.au · linkedin.com/jobs · indeed.com.au |
| Khác / Remote | linkedin.com/jobs · indeed.com · glassdoor.com · remote.co |

---

## Pipeline

```
CV text + location + preferences
  │
  ▼
[1] profile   — 1 Haiku call: skills matrix · level · title groups · strengths/gaps
  │             (cache theo CV hash + prompt version → lần sau $0)
  ▼
[2] search    — query planner (code) → Serper song song → dedup URL + dedup cross-run
  │
  ▼
[3] verify    — HTTP HEAD/GET song song (code, 0 LLM) · trusted-domain theo hostname
  │             · skip link chết đã cache
  ▼
[4] enrich    — fetch trang job song song → Haiku trích fields theo batch
  │             (link gắn bằng code theo index — LLM không bao giờ chép URL)
  ├── < 6 jobs? → [4b] fallback: Sonnet researcher agent tìm thêm URL
  ▼
[5] score     — Haiku đưa sub-scores (skill/role/preference) theo batch
  │             → Match% = 0.40A + 0.35B + 0.25C tính bằng code
  ▼
[6] improve   — 1 Haiku call: rewritten bullets · missing skills · executive summary · action plan
  │
  ▼
[7] report    — Jinja2 template (0 LLM) → outputs/report.md + outputs/report.html
```

---

## Cấu trúc thư mục

```
hunt_job/
├── src/hunt_job/
│   ├── steps/
│   │   ├── profile.py           # Stage 1 — CV profile (Haiku, cached)
│   │   ├── search.py            # Stage 2 — query planner + Serper song song
│   │   ├── verify.py            # Stage 3 — link check song song + trusted domains
│   │   ├── enrich.py            # Stage 4 — fetch trang + trích fields (Haiku batch)
│   │   ├── research_fallback.py # Stage 4b — Sonnet gap-filler agent (duy nhất)
│   │   ├── match.py             # Stage 5 — sub-scores LLM, công thức bằng code
│   │   ├── improve.py           # Stage 6 — gợi ý CV + prose báo cáo
│   │   └── report.py            # Stage 7 — Jinja2 report (0 LLM)
│   ├── tools/
│   │   └── job_tools.py         # Serper search tool (cho fallback agent)
│   ├── utils/
│   │   ├── llm_client.py        # LiteLLM helper: throttle proxy + usage tracking
│   │   ├── cv_cache.py          # Cache versioned + TTL theo CV hash
│   │   ├── jobs_store.py        # SQLite: dedup cross-run + dead-link cache
│   │   ├── cv_parser.py         # Parse PDF: text layer + OCR fallback
│   │   ├── cv_generator.py      # Tạo DOCX gợi ý CV (safe write qua temp file)
│   │   ├── html_report.py       # Build báo cáo HTML + pipeline sidebar widget
│   │   ├── pipeline_tracker.py  # Ghi trạng thái pipeline cho Streamlit
│   │   ├── metrics.py           # Đếm token + chi phí CHÍNH XÁC theo từng call
│   │   ├── proxy_client.py      # gwai User-Agent interceptor + throttle
│   │   └── json_parse.py        # Strip ```json fences, validate Pydantic model
│   ├── pipeline.py              # Orchestrator: chạy 7 stage tuần tự
│   ├── schemas.py               # CVProfile · JobItem · JobScore · MatchedJob · ImproveSuggestions
│   └── main.py                  # Entry point CLI: run(cv_path, location)
├── streamlit_app.py             # UI chính
├── scripts/
│   ├── benchmark.py             # Chạy N lần, xuất biểu đồ metrics
│   ├── smoke_test.py            # Test offline (không gọi API): 40 checks
│   └── html_to_cv_pdf.py        # Chuyển HTML CV → PDF (Playwright)
├── outputs/                     # Kết quả chạy + jobs.db + cv_cache — gitignore
├── .env                         # API keys — gitignore
└── .env.example                 # Template
```

---

## Yêu cầu

| Thành phần | Phiên bản |
|---|---|
| Python | >=3.10, <3.14 |
| uv | latest |
| Tesseract OCR | optional — chỉ cần cho PDF ảnh / Canva |

---

## Cài đặt

```bash
# 1. Cài uv
pip install uv

# 2. Vào thư mục dự án
cd hunt_job

# 3. Cài dependencies
uv sync

# 4. Tạo .env từ template
copy .env.example .env
```

**Cài Tesseract (Windows) — chỉ khi dùng PDF ảnh / Canva:**

```powershell
winget install UB-Mannheim.TesseractOCR
```

---

## Cấu hình `.env`

```env
# LLM models
MODEL=anthropic/claude-sonnet-4-6
MODEL_CHEAP=anthropic/claude-haiku-4-5

# API keys
ANTHROPIC_API_KEY=sk-ant-xxxxxxxxxxxx
SERPER_API_KEY=xxxxxxxxxxxx

# Proxy gwai.cloud (bỏ comment khi dùng)
# ANTHROPIC_BASE_URL=https://1gw.gwai.cloud
# PROXY_MIN_REQUEST_INTERVAL=12
# ANTHROPIC_MAX_RETRIES=6

# Cache / store (tuỳ chọn)
# CV_CACHE_TTL_DAYS=30
# DEAD_LINK_TTL_DAYS=7

# Tesseract (bỏ comment nếu không trên PATH)
# TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
```

- Anthropic key: https://console.anthropic.com
- Serper key: https://serper.dev (miễn phí 2 500 queries/tháng)

---

## Chạy

### Streamlit UI

```bash
uv run streamlit run streamlit_app.py
```

Mở `http://localhost:8501` → upload CV (PDF) hoặc dán text → nhập địa điểm → **Chạy AI Agent**.

### CLI

```bash
uv run python -m hunt_job.main
```

### Smoke test (offline, không tốn API)

```bash
uv run python scripts/smoke_test.py
```

### Benchmark

```bash
uv run python scripts/benchmark.py --runs 3
```

### Chuyển HTML CV → PDF

```bash
uv run python scripts/html_to_cv_pdf.py <file.html> outputs/cv.pdf
```

---

## Output

| File | Nội dung |
|---|---|
| `outputs/report.html` | Báo cáo HTML đầy đủ |
| `outputs/report.md` | Báo cáo markdown gốc |
| `outputs/my_cv_updated.docx` | CV gợi ý sau tối ưu |
| `outputs/run_history.jsonl` | Lịch sử token / chi phí (chính xác theo model) |
| `outputs/jobs.db` | SQLite: jobs đã thấy + link chết |
| `outputs/cv_cache/` | Cache CV profile theo hash |

---

## Chi phí ước tính

| Model | Stage | Ước tính / run |
|---|---|---|
| Claude Haiku | profile + enrich + score + improve | ~$0.005–0.015 |
| Claude Sonnet | fallback researcher (chỉ khi thiếu job) | $0 hoặc ~$0.02–0.04 |
| **Tổng** | | **~$0.01–0.05** (CV cache hit còn rẻ hơn) |

So với kiến trúc 5-agent cũ (~$0.05–0.10/run): link verification và report không còn tốn LLM, Sonnet chỉ chạy khi cần.

---

## Xử lý lỗi thường gặp (proxy gwai.cloud)

| Lỗi | Cách xử lý |
|---|---|
| 429 rate limit | Tăng `PROXY_MIN_REQUEST_INTERVAL=15` |
| 402 billing | Nạp credit trên dashboard gwai |
| 403 blocked | User-Agent đã tự xử lý — không cần sửa |

---

## Tuỳ chỉnh

- `src/hunt_job/steps/search.py` — thêm/bớt job board, khu vực, số query
- `src/hunt_job/steps/verify.py` — danh sách trusted domains
- `src/hunt_job/steps/match.py` — trọng số chấm điểm (0.40 / 0.35 / 0.25)
- `src/hunt_job/steps/report.py` — template báo cáo (Jinja2)
- Prompt các stage nằm ngay đầu mỗi file trong `steps/` — đổi prompt nhớ tăng `*_PROMPT_VERSION` để invalidate cache
