# AI Job Matcher Agent

Multi-agent AI tự động tìm việc phù hợp với CV. Upload CV + chọn địa điểm → 5 agent phân tích, tìm việc, chấm điểm, gợi ý tối ưu CV, xuất báo cáo HTML.

Xây dựng trên [CrewAI](https://crewai.com) + [Streamlit](https://streamlit.io).

---

## Tính năng

- **5 agent tuần tự** — researcher, analyzer, matcher, improver, reporter
- **Tự phân tích CV** — agent tự trích kỹ năng, tự đặt tên job category phù hợp với từng người
- **Tìm kiếm 12+ job thực** — link xác minh HTTP trước khi đưa vào kết quả
- **Đa địa điểm** — chọn bất kỳ thành phố/quốc gia; platform tìm kiếm tự điều chỉnh theo khu vực
- **Kết quả chi tiết** — mức lương, đãi ngộ, kỹ năng bắt buộc, thử thách của từng role
- **Parse CV thông minh** — PDF có text layer + OCR fallback (Tesseract) cho PDF ảnh/Canva
- **Mix LLM theo giá** — Sonnet cho research + match; Haiku cho analyze + improve + report
- **Báo cáo HTML** — xuất file `.html` đẹp, mở được trực tiếp trên trình duyệt
- **Hỗ trợ proxy** — tương thích gwai.cloud (Anthropic-compatible)

---

## Inputs

| Input | Mô tả | Mặc định |
|---|---|---|
| `cv_text` | Nội dung CV (parse từ PDF hoặc dán thủ công) | — |
| `location` | Địa điểm tìm việc | `Ho Chi Minh City, Vietnam` |

Platform tìm kiếm được chọn tự động theo `location`:

| Khu vực | Nền tảng |
|---|---|
| Vietnam | itviec.com · vietnamworks.com · topcv.vn · topdev.vn · glints.com · linkedin.com/jobs |
| Singapore / SEA | linkedin.com/jobs · glints.com · jobstreet.com · indeed.com |
| Australia / NZ | seek.com.au · linkedin.com/jobs · indeed.com.au |
| Khác / Remote | linkedin.com/jobs · indeed.com · glassdoor.com · wellfound.com |

---

## Pipeline

```
CV text + location
  │
  ▼
[1] job_researcher  — tự trích skill từ CV → tạo search queries → verify link
                      → JobList JSON (salary · benefits · required_skills · challenges)
  │
  ▼
[2] cv_analyzer     — Skills Matrix · Experience Summary · Strengths & Gaps
  │
  ▼
[3] job_matcher     — Match% + Apply Prob% (bảng markdown, sort theo điểm)
  │
  ▼
[4] cv_improver     — rewritten_bullets · missing_skills · keywords · quick_wins (JSON)
  │
  ▼
[5] final_reporter  — Báo cáo tổng hợp → outputs/report.md + outputs/report.html
```

---

## Cấu trúc thư mục

```
hunt_job/
├── src/hunt_job/
│   ├── config/
│   │   ├── agents.yaml          # Định nghĩa 5 agent
│   │   └── tasks.yaml           # Định nghĩa 5 task (dùng {cv_text} và {location})
│   ├── tools/
│   │   └── job_tools.py         # SerperDevTool + JobLinkCheckerTool
│   ├── utils/
│   │   ├── cv_parser.py         # Parse PDF: text layer + OCR fallback
│   │   ├── cv_generator.py      # Tạo DOCX gợi ý CV (safe write qua temp file)
│   │   ├── html_report.py       # Build báo cáo HTML + pipeline sidebar widget
│   │   ├── pipeline_tracker.py  # Event listener → cập nhật trạng thái theo từng task
│   │   ├── metrics.py           # Đếm token + chi phí → outputs/run_history.jsonl
│   │   ├── proxy_client.py      # gwai User-Agent interceptor + throttle
│   │   └── json_parse.py        # Strip ```json fences, validate Pydantic model
│   ├── crew.py                  # @CrewBase · agents · tasks · before/after hooks
│   ├── guardrails.py            # Validate JSON output + kiểm tra định dạng link
│   ├── schemas.py               # JobList · JobItem · ImproveSuggestions (Pydantic)
│   └── main.py                  # Entry point CLI: run(cv_path, location)
├── streamlit_app.py             # UI chính
├── scripts/
│   ├── benchmark.py             # Chạy N lần, xuất biểu đồ metrics
│   └── html_to_cv_pdf.py        # Chuyển HTML CV → PDF (Playwright)
├── outputs/                     # Kết quả chạy — gitignore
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
# CREW_MAX_RPM=2
# ANTHROPIC_MAX_RETRIES=6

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
# hoặc
crewai run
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
| `outputs/run_history.jsonl` | Lịch sử token / chi phí |

---

## Chi phí ước tính

| Model | Task | Ước tính / run |
|---|---|---|
| Claude Sonnet | research + match | ~$0.04–0.08 |
| Claude Haiku | analyze + improve + report | ~$0.01–0.02 |
| **Tổng** | | **~$0.05–0.10** |

---

## Xử lý lỗi thường gặp (proxy gwai.cloud)

| Lỗi | Cách xử lý |
|---|---|
| 429 rate limit | Tăng `PROXY_MIN_REQUEST_INTERVAL=15`, giảm `CREW_MAX_RPM=1` |
| 402 billing | Nạp credit trên dashboard gwai |
| 403 blocked | Interceptor đã tự xử lý — không cần sửa |

---

## Tuỳ chỉnh

Chỉ cần sửa YAML — không cần chạm vào Python:

- `src/hunt_job/config/agents.yaml` — vai trò, mục tiêu, hành vi từng agent
- `src/hunt_job/config/tasks.yaml` — mô tả task, định dạng output, context dependencies
