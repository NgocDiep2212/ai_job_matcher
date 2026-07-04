"""Build styled HTML report from crew markdown output."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import markdown

REPORT_CSS = """
:root {
  --bg:       #f5f7fa;
  --surface:  #ffffff;
  --surface2: #f0f4f8;
  --border:   #dde3ed;
  --accent:   #2563eb;
  --accent2:  #059669;
  --accent3:  #7c3aed;
  --text:     #1e293b;
  --muted:    #64748b;
  --warn:     #d97706;
  --danger:   #dc2626;
  --success:  #059669;
  --shadow:   0 4px 24px rgba(37,99,235,.08);
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  font-family: 'Inter', 'SF Pro Display', -apple-system, BlinkMacSystemFont,
               'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.6;
  font-size: 15px;
  padding: 28px 16px;
}
.wrap {
  max-width: 960px;
  margin: 0 auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 16px;
  overflow: hidden;
  box-shadow: var(--shadow);
}
.topbar {
  height: 5px;
  background: linear-gradient(90deg, #2563eb 0%, #7c3aed 50%, #059669 100%);
}
.header {
  padding: 30px 36px 22px;
  border-bottom: 1px solid var(--border);
  background: linear-gradient(135deg, #eff6ff 0%, #f0fdf4 100%);
}
.header h1 {
  font-size: 1.8rem;
  font-weight: 700;
  letter-spacing: -0.025em;
  margin-bottom: 6px;
  background: linear-gradient(90deg, #2563eb, #7c3aed);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
}
.header .meta {
  color: var(--muted);
  font-size: 0.88rem;
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  align-items: center;
}
.header .badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  background: #dbeafe;
  color: #1d4ed8;
  border-radius: 20px;
  padding: 2px 10px;
  font-size: 0.78rem;
  font-weight: 500;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 14px;
  padding: 20px 36px;
  background: var(--surface2);
  border-bottom: 1px solid var(--border);
}
.metric {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px 16px;
  box-shadow: 0 1px 4px rgba(0,0,0,.04);
}
.metric .label {
  font-size: 0.72rem;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  font-weight: 600;
}
.metric .value {
  font-size: 1.3rem;
  font-weight: 700;
  color: var(--accent);
  margin-top: 5px;
  letter-spacing: -0.02em;
}
.content { padding: 28px 36px 40px; }
.content h1 {
  font-size: 1.55rem;
  margin: 1.8rem 0 0.8rem;
  color: var(--accent);
  font-weight: 700;
  letter-spacing: -0.02em;
}
.content h1:first-child { margin-top: 0; }
.content h2 {
  font-size: 1.1rem;
  margin: 1.8rem 0 0.7rem;
  padding: 8px 12px;
  border-left: 4px solid var(--accent);
  border-radius: 0 6px 6px 0;
  background: #eff6ff;
  color: #1e40af;
  font-weight: 600;
}
.content h3 {
  font-size: .97rem;
  margin: 1.3rem 0 0.5rem;
  color: var(--accent3);
  font-weight: 600;
}
.content p { margin: 0.7rem 0; color: #334155; line-height: 1.7; }
.content ul, .content ol { margin: 0.5rem 0 0.8rem 1.4rem; }
.content li { margin: 0.4rem 0; color: #334155; }
.content strong { color: #1e293b; font-weight: 600; }
.content a {
  color: var(--accent);
  text-decoration: none;
  font-weight: 500;
  border-bottom: 1px solid #bfdbfe;
  transition: color .15s, border-color .15s;
}
.content a:hover { color: #1d4ed8; border-color: #1d4ed8; }
.table-wrap {
  overflow-x: auto;
  margin: 1.1rem 0;
  border-radius: 10px;
  box-shadow: 0 1px 6px rgba(0,0,0,.05);
  overflow-y: visible;
}
.content table {
  /* width: max-content lets the table grow as wide as content needs (triggers
     horizontal scroll on .table-wrap for many-column tables like the job list).
     min-width: 100% ensures narrow tables still fill the container. */
  width: max-content;
  min-width: 100%;
  border-collapse: collapse;
  font-size: 0.85rem;
}
.content thead { background: linear-gradient(90deg, #2563eb, #7c3aed); }
.content th {
  color: #fff;
  text-align: left;
  padding: 11px 14px;
  font-weight: 600;
  font-size: 0.83rem;
  text-transform: uppercase;
  letter-spacing: .04em;
  white-space: nowrap;
}
.content td {
  padding: 10px 14px;
  border-bottom: 1px solid #f1f5f9;
  vertical-align: top;
  color: #334155;
}
.content tr:hover td { background: #f8fafc; }
.content tr:last-child td { border-bottom: none; }
.content code {
  background: #f1f5f9;
  color: #7c3aed;
  padding: 2px 7px;
  border-radius: 5px;
  font-size: 0.86em;
  font-family: 'Consolas', 'Cascadia Code', 'Fira Code', ui-monospace, monospace;
}
.content blockquote {
  border-left: 4px solid var(--accent2);
  background: #f0fdf4;
  padding: 12px 16px;
  margin: 1.1rem 0;
  border-radius: 0 8px 8px 0;
  color: #166534;
  font-style: italic;
}
.link-badge {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 12px; font-size: .78rem; font-weight: 600;
}
.link-badge.verified { background: #dcfce7; color: #166534; }
.link-badge.unverified { background: #fef3c7; color: #92400e; }
.footer {
  padding: 18px 36px;
  border-top: 1px solid var(--border);
  font-size: 0.8rem;
  color: var(--muted);
  text-align: center;
  background: var(--surface2);
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.footer a { color: var(--muted); border: none; }
@media (max-width: 600px) {
  body { padding: 12px 8px; }
  .header, .content { padding-left: 20px; padding-right: 20px; }
  .metrics { padding: 16px 20px; }
}
"""

PIPELINE_STEPS = [
    ("profile", "Phân tích CV", "Haiku · cache theo CV hash"),
    ("search", "Tìm việc (song song, 4+ nền tảng)", "Serper · query planner"),
    ("verify_extract", "Xác minh link + trích xuất", "HTTP song song + Haiku"),
    ("match", "Chấm điểm match", "Haiku · tính điểm bằng code"),
    ("report", "Gợi ý CV + báo cáo", "Haiku + Jinja2 template"),
]


def markdown_to_html_body(md: str) -> str:
    html = markdown.markdown(
        md,
        extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
    )
    # Wrap every <table> in a scrollable container so wide tables don't overflow
    # on narrow screens. `display: block` on <table> breaks table layout in some
    # browsers; a wrapper div is the correct approach.
    html = html.replace("<table>", '<div class="table-wrap"><table>')
    html = html.replace("</table>", "</table></div>")
    return html


def build_report_html(
    report_markdown: str,
    metrics: dict[str, Any] | None = None,
    title: str = "Job Match Report",
) -> str:
    body_html = markdown_to_html_body(report_markdown)
    generated = datetime.now().strftime("%d/%m/%Y %H:%M")

    metrics_html = ""
    if metrics:
        cards = [
            ("Tổng token", f"{metrics.get('total_tokens', 0):,}"),
            ("Chi phí ước tính", f"${metrics.get('cost_blended_usd', 0):.4f}"),
            ("Thời gian", f"{metrics.get('elapsed_seconds', 0):.1f}s"),
            ("Input / Output", f"{metrics.get('prompt_tokens', 0):,} / {metrics.get('completion_tokens', 0):,}"),
        ]
        metrics_html = '<div class="metrics">' + "".join(
            f'<div class="metric"><div class="label">{label}</div>'
            f'<div class="value">{val}</div></div>'
            for label, val in cards
        ) + "</div>"

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>{REPORT_CSS}</style>
</head>
<body>
<div class="wrap">
  <div class="topbar"></div>
  <div class="header">
    <h1>🔥 {title}</h1>
    <div class="meta">
      <span>📅 {generated}</span>
      <span class="badge">🤖 CrewAI · Sonnet/Haiku</span>
      <span class="badge">🇻🇳 Vietnam Jobs</span>
    </div>
  </div>
  {metrics_html}
  <div class="content">
    {body_html}
  </div>
  <div class="footer">
    <span>Generated by <strong>hunt_job</strong> · AI Job Matcher Agent</span>
    <span>Links verified at generation time — check manually if expired</span>
  </div>
</div>
</body>
</html>"""


def save_report_html(
    report_markdown: str,
    output_path: str | Path = "outputs/report.html",
    metrics: dict[str, Any] | None = None,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    html = build_report_html(report_markdown, metrics=metrics)
    path.write_text(html, encoding="utf-8")
    return path


def render_pipeline_html(steps: list[tuple[str, str, str]]) -> str:
    """HTML fragment for the Streamlit pipeline sidebar widget.

    Designed to be rendered with st.html() (inline in page context, not an iframe).
    Uses scoped CSS — no body{} rules, no external font imports needed.
    """
    icons = {"done": "✅", "running": "⏳", "pending": "○", "error": "❌"}
    rows = []
    for _tid, label, state in steps:
        icon = icons.get(state, "○")
        cls = f"pl-step pl-step-{state}"
        rows.append(
            f'<div class="{cls}"><span class="pl-icon">{icon}</span>'
            f'<span class="pl-label">{label}</span></div>'
        )
    return f"""<style>
  .pl-wrap {{
    font-family: inherit;
    font-size: 13px;
    line-height: 1.4;
    padding: 2px 0;
  }}
  .pl-step {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 12px;
    margin: 4px 0;
    border-radius: 9px;
    border: 1px solid #e2e8f0;
    background: #f8fafc;
    color: #475569;
    font-weight: 500;
  }}
  .pl-step-done  {{ border-color:#bbf7d0; background:#f0fdf4; color:#166534; }}
  .pl-step-running {{
    border-color:#bfdbfe; background:#eff6ff; color:#1d4ed8;
    animation: pl-pulse 1.4s ease-in-out infinite;
  }}
  .pl-step-pending {{ opacity:.5; color:#94a3b8; }}
  .pl-step-error  {{ border-color:#fecaca; background:#fef2f2; color:#991b1b; }}
  @keyframes pl-pulse {{ 0%,100%{{opacity:1}} 50%{{opacity:.6}} }}
  .pl-icon  {{ width:1.4em; text-align:center; font-size:1.05em; }}
  .pl-label {{ flex:1; }}
</style>
<div class="pl-wrap">{''.join(rows)}</div>"""
