"""Streamlit dashboard — Job Matcher pipeline with live progress + HTML report."""
import base64
import logging
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

# Must run before any library imports to take effect.
logging.getLogger("pdfminer").setLevel(logging.ERROR)
logging.getLogger("LiteLLM").setLevel(logging.ERROR)
logging.getLogger("litellm").setLevel(logging.ERROR)

import pandas as pd
import streamlit as st

from src.hunt_job.pipeline import run_pipeline
from src.hunt_job.utils.cv_generator import generate_updated_cv
from src.hunt_job.utils.cv_parser import parse_cv, validate_cv_text
from src.hunt_job.utils.html_report import (
    PIPELINE_STEPS,
    build_report_html,
    render_pipeline_html,
    save_report_html,
)
from src.hunt_job.utils.metrics import (
    DEFAULT_HISTORY_PATH,
    load_history,
    log_run,
    summarize_usages,
)
from src.hunt_job.utils.pipeline_tracker import (
    read_pipeline_status,
    status_to_step_tuples,
    write_pipeline_status,
)

SMART_MODEL = os.getenv("MODEL", "anthropic/claude-sonnet-4-6")
CHEAP_MODEL = os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5")
REPORT_HTML_PATH = "outputs/report.html"

# Original stdout before Streamlit may intercept it — used to force terminal output.
_TERMINAL = sys.__stdout__


def _tprint(*args) -> None:
    """Print directly to the terminal, bypassing any Streamlit stdout capture."""
    _TERMINAL.write(" ".join(str(a) for a in args) + "\n")
    _TERMINAL.flush()


def _html_iframe(html: str, height: int) -> None:
    """Render an HTML string in an isolated iframe using a base64 data URI.

    st.iframe() requires a URL (not raw HTML), so we encode the content.
    """
    encoded = base64.b64encode(html.encode("utf-8")).decode("ascii")
    st.iframe(f"data:text/html;base64,{encoded}", height=height)

APP_CSS = """
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

  /* ── Global ── */
  .stApp, [data-testid="stAppViewContainer"] {
    background: #f5f7fa !important;
    font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
  }

  /* ── Sidebar ── */
  [data-testid="stSidebar"] {
    background: #ffffff !important;
    border-right: 1px solid #e2e8f0 !important;
  }
  [data-testid="stSidebar"] .block-container { padding-top: 1rem; }
  [data-testid="stSidebar"] h2, [data-testid="stSidebar"] h3,
  [data-testid="stSidebar"] h4 { color: #1e293b !important; }

  /* ── Hero banner ── */
  .hero {
    background: linear-gradient(135deg, #eff6ff 0%, #f0fdf4 60%, #faf5ff 100%);
    border: 1px solid #dde3ed;
    border-top: 4px solid;
    border-image: linear-gradient(90deg,#2563eb,#7c3aed,#059669) 1;
    border-radius: 0 0 14px 14px;
    padding: 1.35rem 1.75rem 1.2rem;
    margin-bottom: 1.25rem;
    box-shadow: 0 2px 16px rgba(37,99,235,.07);
  }
  .hero h1 {
    font-size: 1.75rem; margin: 0 0 .3rem; font-weight: 700;
    background: linear-gradient(90deg,#2563eb,#7c3aed);
    -webkit-background-clip: text; -webkit-text-fill-color: transparent;
    background-clip: text;
  }
  .hero p { color: #64748b; margin: 0; font-size: .92rem; }

  /* ── Cards ── */
  .card {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
    padding: 1.1rem 1.2rem;
    margin-bottom: .85rem;
    box-shadow: 0 1px 8px rgba(0,0,0,.04);
  }
  .card h3 { color: #1e293b !important; margin-bottom: .5rem; font-size: 1rem; }

  /* ── Metrics ── */
  div[data-testid="stMetric"] {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    padding: .75rem 1rem;
    box-shadow: 0 1px 6px rgba(0,0,0,.04);
  }
  div[data-testid="stMetric"] label { color: #64748b !important; font-size: .78rem !important; font-weight: 600 !important; text-transform: uppercase; letter-spacing: .05em; }
  div[data-testid="stMetric"] [data-testid="stMetricValue"] { color: #2563eb !important; font-size: 1.3rem !important; font-weight: 700 !important; }

  /* ── Buttons ── */
  .stButton > button[kind="primary"] {
    background: linear-gradient(90deg, #2563eb, #7c3aed) !important;
    border: none !important;
    color: #fff !important;
    font-weight: 600 !important;
    font-size: .95rem !important;
    border-radius: 10px !important;
    padding: .65rem 1.4rem !important;
    box-shadow: 0 2px 10px rgba(37,99,235,.25) !important;
    transition: filter .15s !important;
  }
  .stButton > button[kind="primary"]:hover {
    filter: brightness(1.08) !important;
    box-shadow: 0 4px 16px rgba(37,99,235,.35) !important;
  }
  .stButton > button[kind="primary"]:disabled {
    background: #94a3b8 !important;
    box-shadow: none !important;
  }

  /* ── Tabs ── */
  .stTabs [data-baseweb="tab-list"] { gap: 6px; border-bottom: 2px solid #e2e8f0 !important; }
  .stTabs [data-baseweb="tab"] {
    background: #f8fafc; border-radius: 8px 8px 0 0;
    border: 1px solid #e2e8f0; border-bottom: none;
    color: #64748b; font-weight: 500; padding: .5rem 1.1rem;
  }
  .stTabs [aria-selected="true"] {
    background: #ffffff !important; color: #2563eb !important;
    border-color: #bfdbfe !important; border-bottom-color: #ffffff !important;
    font-weight: 600 !important;
  }

  /* ── st.status / expander ── */
  [data-testid="stExpander"] {
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px;
  }

  /* ── Upload widget ── */
  [data-testid="stFileUploader"] {
    background: #ffffff; border: 2px dashed #bfdbfe;
    border-radius: 10px; padding: .5rem;
  }
  [data-testid="stFileUploader"]:hover { border-color: #2563eb; }

  /* ── Text area ── */
  .stTextArea textarea {
    border-radius: 8px !important; border: 1px solid #e2e8f0 !important;
    background: #fafafa !important; font-size: .9rem !important;
  }
  .stTextArea textarea:focus { border-color: #2563eb !important; box-shadow: 0 0 0 3px rgba(37,99,235,.12) !important; }

  /* ── Info / success / error ── */
  [data-testid="stAlert"] { border-radius: 10px !important; }

  /* ── Pipeline native ── */
  .pipeline-native .step-row {
    display: flex; align-items: center; gap: 11px;
    padding: 9px 13px; margin: 5px 0;
    border-radius: 9px; border: 1px solid #e2e8f0;
    background: #f8fafc; font-size: .88rem; color: #475569;
    font-weight: 500;
  }
  .pipeline-native .done {
    border-color: #bbf7d0; background: #f0fdf4; color: #166534;
  }
  .pipeline-native .running {
    border-color: #bfdbfe; background: #eff6ff; color: #1d4ed8;
    animation: pulse-light 1.4s ease-in-out infinite;
  }
  .pipeline-native .pending { opacity: .55; }
  .pipeline-native .error { border-color: #fecaca; background: #fef2f2; color: #991b1b; }
  @keyframes pulse-light { 0%,100%{opacity:1}50%{opacity:.7} }

  /* ── Bar chart / dataframe ── */
  [data-testid="stVegaLiteChart"] { border-radius: 10px; overflow: hidden; }

  /* ── Divider ── */
  hr { border-color: #e2e8f0 !important; }

  #MainMenu, footer { visibility: hidden; }
</style>
"""


def _format_api_error(exc: BaseException) -> str | None:
    from src.hunt_job.utils.api_errors import format_api_error

    return format_api_error(exc)


def _init_session() -> None:
    defaults = {
        "run_complete": False,
        "pipeline_steps": status_to_step_tuples(read_pipeline_status()),
        "report_html": "",
        "report_md": "",
        "metrics_dict": None,
        "docx_path": None,
        "crew_job": None,
        "crew_error": None,
        "location": "Ho Chi Minh City, Vietnam",
        "job_preferences": "",
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def _render_pipeline_sidebar() -> None:
    st.markdown("#### Pipeline status")
    steps = st.session_state.pipeline_steps
    # st.html() renders inline in the page context (no sandbox, no FOUC, fonts inherited)
    st.html(render_pipeline_html(steps))
    if st.session_state.run_complete:
        st.success("Complete")
    elif st.session_state.crew_job:
        st.info("Pipeline running…")
    elif any(s[2] == "running" for s in steps):
        st.info("Processing…")
    else:
        st.caption("Upload a CV and click **Run AI Agent**")


def _render_native_pipeline(steps: list[tuple[str, str, str]], container) -> None:
    icons = {"done": "✅", "running": "⏳", "pending": "○", "error": "❌"}
    with container:
        st.markdown('<div class="pipeline-native">', unsafe_allow_html=True)
        for _tid, label, state in steps:
            icon = icons.get(state, "○")
            st.markdown(
                f'<div class="step-row {state}">'
                f'<span>{icon}</span><span><strong>{label}</strong></span></div>',
                unsafe_allow_html=True,
            )
        st.markdown("</div>", unsafe_allow_html=True)


def _run_crew_job(job: dict) -> None:
    """Execute the pipeline; update UI via per-stage callback (same thread)."""
    cv_text = job["cv_text"]
    location = job.get("location", "Ho Chi Minh City, Vietnam")
    job_preferences = job.get("job_preferences") or "No specific preferences"
    run_label = job["label"]
    cv_path = job.get("cv_path")

    write_pipeline_status(0, running=True)
    st.session_state.pipeline_steps = status_to_step_tuples(read_pipeline_status())

    main_pipe = st.container()
    step_placeholders: list = []

    with main_pipe:
        st.markdown("### Live progress")
        for _, label, _ in PIPELINE_STEPS:
            ph = st.empty()
            ph.info(f"○ {label} — pending")
            step_placeholders.append(ph)

    progress = st.progress(0, text="Starting pipeline…")

    def on_step(completed: int, _label: str) -> None:
        write_pipeline_status(completed, running=completed < len(PIPELINE_STEPS))
        for i, (_, lab, _) in enumerate(PIPELINE_STEPS):
            if i < completed:
                step_placeholders[i].success(f"✅ {lab}")
            elif i == completed and completed < len(PIPELINE_STEPS):
                step_placeholders[i].warning(f"⏳ {lab} — running…")
        st.session_state.pipeline_steps = status_to_step_tuples(read_pipeline_status())
        progress.progress(
            min(completed / len(PIPELINE_STEPS), 1.0),
            text=f"Completed {completed}/{len(PIPELINE_STEPS)} steps",
        )

    with st.status("Pipeline running…", expanded=True) as status:
        start = time.perf_counter()
        # Restore original terminal stdout so pipeline logs appear in the terminal.
        # Streamlit may redirect sys.stdout to its own buffer inside st.status() context.
        _captured_stdout = sys.stdout
        sys.stdout = _TERMINAL
        try:
            _tprint("=== [JobMatcher] pipeline starting ===")
            result = run_pipeline(
                cv_text,
                location=location,
                job_preferences=job_preferences,
                on_step=on_step,
            )
            _tprint("=== [JobMatcher] pipeline completed ===")
        except Exception as e:
            sys.stdout = _captured_stdout
            msg = _format_api_error(e)
            st.session_state.crew_error = str(e)
            data = read_pipeline_status()
            completed = int(data.get("completed", 0))
            write_pipeline_status(
                completed, running=False, error=True, error_at=completed
            )
            st.session_state.pipeline_steps = status_to_step_tuples(read_pipeline_status())
            if msg:
                st.error(msg)
            status.update(label="Error", state="error", description=msg)
            raise
        finally:
            sys.stdout = _captured_stdout
        elapsed = time.perf_counter() - start
        status.update(label="Complete!", state="complete")

    for i, (_, label, _) in enumerate(PIPELINE_STEPS):
        step_placeholders[i].success(f"✅ {label}")
    progress.progress(1.0, text="All steps finished")

    write_pipeline_status(len(PIPELINE_STEPS), running=False)
    st.session_state.pipeline_steps = status_to_step_tuples(read_pipeline_status())

    metrics = summarize_usages(
        result.usages,
        elapsed_seconds=elapsed,
        smart_model=SMART_MODEL,
        cheap_model=CHEAP_MODEL,
        label=run_label,
    )
    log_run(metrics)

    report_md = result.report_md

    metrics_dict = asdict(metrics)
    html_path = save_report_html(report_md, REPORT_HTML_PATH, metrics=metrics_dict)
    report_html = html_path.read_text(encoding="utf-8")

    st.session_state.run_complete = True
    st.session_state.report_md = report_md
    st.session_state.report_html = report_html
    st.session_state.metrics_dict = metrics_dict
    st.session_state.crew_error = None

    if cv_path and os.path.exists(cv_path):
        try:
            os.remove(cv_path)
        except OSError:
            pass

    try:
        # Pass the structured improvements JSON directly (the template report
        # no longer embeds raw JSON for cv_generator to fish out).
        suggestions_json = (
            result.improvements.model_dump_json() if result.improvements else report_md
        )
        docx_path = generate_updated_cv(cv_text, suggestions_json, "outputs/my_cv_updated.docx")
        st.session_state.docx_path = str(docx_path)
    except PermissionError:
        st.session_state.docx_path = None
        st.warning(
            "Could not write `my_cv_updated.docx` — close the file if it is open in Word/IDE, "
            "then download the HTML report or run again."
        )
    except OSError as e:
        st.session_state.docx_path = None
        st.warning(f"Could not create DOCX file: {e}")


_init_session()
st.set_page_config(
    page_title="AI Job Matcher",
    page_icon="🔥",
    layout="wide",
    initial_sidebar_state="expanded",
)
st.markdown(APP_CSS, unsafe_allow_html=True)

# --- Phase 2: run queued crew job (sidebar will show "running" on this pass) ---
if st.session_state.crew_job and not st.session_state.run_complete:
    with st.sidebar:
        _render_pipeline_sidebar()
    _loc = st.session_state.get("location", "Ho Chi Minh City, Vietnam")
    st.markdown(
        '<div class="hero"><h1>🔥 AI Job Matcher</h1>'
        f"<p>Analyzing CV and finding matching jobs in <strong>{_loc}</strong>…</p></div>",
        unsafe_allow_html=True,
    )
    job = st.session_state.crew_job
    st.session_state.crew_job = None
    try:
        _run_crew_job(job)
        st.rerun()
    except Exception:
        st.session_state.crew_job = None
        st.stop()

# --- Normal page ---
with st.sidebar:
    _render_pipeline_sidebar()
    st.divider()
    with st.expander("5-step details", expanded=False):
        for _task_id, label, detail in PIPELINE_STEPS:
            st.markdown(f"**{label}**  \n_{detail}_")
    st.divider()
    loc = st.session_state.get("location", "Ho Chi Minh City, Vietnam")
    st.caption(
        f"📍 Location: **{loc}**  \n"
        "🔍 Job titles: inferred from CV  \n"
        "📌 Boards: chosen by region"
    )

st.markdown(
    '<div class="hero"><h1>🔥 AI Job Matcher Agent</h1>'
    "<p>7-stage pipeline · 1 fallback agent + direct Haiku calls · Skills from CV · "
    "12+ matched jobs · Salary / Benefits / Challenges / Required skills · Verified links</p></div>",
    unsafe_allow_html=True,
)

col_cv, col_run = st.columns([3, 2], gap="large")

with col_cv:
    st.markdown('<div class="card">', unsafe_allow_html=True)
    st.subheader("📄 CV input")
    uploaded_file = st.file_uploader("Upload CV (PDF)", type=["pdf"], label_visibility="collapsed")
    cv_paste = st.text_area(
        "Or paste CV text",
        height=88,
        placeholder="Use when the PDF is image/Canva and has no extractable text…",
    )
    location_input = st.text_input(
        "📍 Job search location",
        value=st.session_state.location,
        placeholder="e.g. Ho Chi Minh City, Vietnam · Singapore · Remote",
        help=(
            "City / country so the pipeline picks the right boards and location. "
            "Examples: 'Hanoi, Vietnam', 'Singapore', 'Australia', 'Remote'."
        ),
    )
    st.session_state.location = location_input.strip() or "Ho Chi Minh City, Vietnam"

    st.markdown("**⚙️ Job preferences** *(optional)*")
    col_p1, col_p2 = st.columns(2)
    with col_p1:
        salary_min = st.text_input(
            "Minimum salary",
            placeholder="e.g. $800, 20M VND",
            key="pref_salary",
        )
        work_mode = st.selectbox(
            "Work mode",
            ["Any", "Remote", "Hybrid", "Onsite"],
            key="pref_work_mode",
        )
    with col_p2:
        company_type = st.selectbox(
            "Company type",
            ["Any", "Startup", "Corporate", "Agency", "Product company"],
            key="pref_company_type",
        )
        exclude_keywords = st.text_input(
            "Exclude (keywords)",
            placeholder="e.g. intern, unpaid, game",
            key="pref_exclude",
        )

    prefs_parts = []
    if salary_min:
        prefs_parts.append(f"Minimum salary: {salary_min}")
    if work_mode != "Any":
        prefs_parts.append(f"Work mode: {work_mode}")
    if company_type != "Any":
        prefs_parts.append(f"Company type: {company_type}")
    if exclude_keywords:
        prefs_parts.append(f"Exclude jobs containing: {exclude_keywords}")
    st.session_state.job_preferences = (
        "; ".join(prefs_parts) if prefs_parts else "No specific preferences"
    )
    st.markdown("</div>", unsafe_allow_html=True)

cv_path: str | None = None
cv_preview = ""
ok = False
cv_msg = ""

if uploaded_file:
    cv_path = f"temp_cv_{uploaded_file.name}"
    with open(cv_path, "wb") as f:
        f.write(uploaded_file.getbuffer())
    cv_preview = parse_cv(cv_path)
    ok, cv_msg = validate_cv_text(cv_preview)
    if not ok and cv_paste and cv_paste.strip():
        cv_preview = cv_paste.strip()
        ok, cv_msg = validate_cv_text(cv_preview)
        st.info("Using pasted CV text.")
    with st.expander("CV preview", expanded=not ok):
        st.text(cv_preview[:4000] + ("…" if len(cv_preview) > 4000 else ""))
        st.caption(f"{len(cv_preview)} characters")
    if not ok:
        st.error(cv_msg)
elif cv_paste and cv_paste.strip():
    cv_preview = cv_paste.strip()
    ok, cv_msg = validate_cv_text(cv_preview)
    with st.expander("CV preview (pasted)", expanded=True):
        st.text(cv_preview[:4000])
    if not ok:
        st.error(cv_msg)

with col_run:
    st.markdown('<div class="card">', unsafe_allow_html=True)
    st.subheader("⚙️ Controls")
    _render_native_pipeline(st.session_state.pipeline_steps, st.container())

    run_label = (
        uploaded_file.name if uploaded_file else ("cv-paste" if cv_paste else "run")
    )
    proxy_note = " ~1–3 min via proxy" if os.getenv("ANTHROPIC_BASE_URL") else " ~30–90 seconds"
    run_clicked = st.button(
        "🔥 Run AI Agent",
        disabled=not ok or bool(st.session_state.crew_job),
        type="primary",
        use_container_width=True,
    )
    if not ok:
        st.caption("Need a valid PDF or pasted CV before running.")
    else:
        st.caption(f"Estimated{proxy_note}")
    st.markdown("</div>", unsafe_allow_html=True)

if run_clicked and ok:
    st.session_state.run_complete = False
    st.session_state.report_html = ""
    st.session_state.docx_path = None
    write_pipeline_status(0, running=True)
    st.session_state.pipeline_steps = status_to_step_tuples(read_pipeline_status())
    st.session_state.crew_job = {
        "cv_text": cv_preview,
        "label": run_label,
        "cv_path": cv_path,
        "location": st.session_state.location,
        "job_preferences": st.session_state.get("job_preferences", "No specific preferences"),
    }
    st.rerun()

if st.session_state.crew_error and not st.session_state.run_complete:
    st.error(f"Previous run failed: {st.session_state.crew_error[:500]}")

# --- Results ---
if st.session_state.run_complete and st.session_state.report_html:
    st.divider()
    m = st.session_state.metrics_dict or {}
    st.subheader("📊 Results")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total tokens", f"{m.get('total_tokens', 0):,}")
    c2.metric("Input / Output", f"{m.get('prompt_tokens', 0):,} / {m.get('completion_tokens', 0):,}")
    c3.metric("Estimated cost", f"${m.get('cost_blended_usd', 0):.4f}")
    c4.metric("Duration", f"{m.get('elapsed_seconds', 0):.1f}s")

    _html_iframe(st.session_state.report_html, height=760)
    col_dl1, col_dl2 = st.columns(2)
    col_dl1.download_button(
        "📥 Download report.html",
        st.session_state.report_html,
        file_name="job_match_report.html",
        mime="text/html",
        use_container_width=True,
    )
    col_dl2.download_button(
        "📝 Download raw markdown",
        st.session_state.report_md or "",
        file_name="job_match_report.md",
        mime="text/markdown",
        use_container_width=True,
    )

    docx_path = st.session_state.docx_path
    if docx_path and Path(docx_path).is_file():
        with open(docx_path, "rb") as f:
            st.download_button(
                "📥 Download suggested CV (.docx)",
                f,
                file_name=Path(docx_path).name,
                use_container_width=True,
            )
    elif Path("outputs/my_cv_updated.docx").is_file():
        with open("outputs/my_cv_updated.docx", "rb") as f:
            st.download_button(
                "📥 Download suggested CV (.docx)",
                f,
                file_name="my_cv_updated.docx",
            )

st.divider()
st.subheader("📈 Run history")
history = load_history(DEFAULT_HISTORY_PATH)
if not history:
    st.info("No history yet — run the pipeline at least once.")
else:
    df = pd.DataFrame(history)
    df["run"] = range(1, len(df) + 1)
    t1, t2, t3, t4 = st.columns(4)
    t1.metric("Runs", len(df))
    t2.metric("Total cost", f"${df['cost_blended_usd'].sum():.4f}")
    t3.metric("Avg / run", f"${df['cost_blended_usd'].mean():.4f}")
    t4.metric("Avg tokens", f"{df['total_tokens'].mean():,.0f}")
    st.bar_chart(df.set_index("run")[["cost_blended_usd"]])
