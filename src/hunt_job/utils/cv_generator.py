"""Generate an ATS-friendly DOCX from CV text and improve_task suggestions."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from docx.shared import Pt, RGBColor, Inches

from hunt_job.utils.json_parse import extract_json_object


# ── Colour palette ─────────────────────────────────────────────────────────────
_BLUE = RGBColor(0x25, 0x63, 0xEB)   # #2563eb
_DARK = RGBColor(0x1E, 0x29, 0x3B)   # #1e293b
_GREY = RGBColor(0x64, 0x74, 0x8B)   # #64748b


# ── Helpers ────────────────────────────────────────────────────────────────────

def _set_spacing(paragraph, before: int = 0, after: int = 4) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pSpacing = OxmlElement("w:spacing")
    pSpacing.set(qn("w:before"), str(before))
    pSpacing.set(qn("w:after"), str(after))
    pPr.append(pSpacing)


def _heading(doc: Document, text: str) -> None:
    """Section heading with blue underline rule."""
    p = doc.add_paragraph()
    _set_spacing(p, before=120, after=40)
    run = p.add_run(text.upper())
    run.bold = True
    run.font.size = Pt(9)
    run.font.color.rgb = _BLUE
    run.font.name = "Calibri"
    # bottom border
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "2563EB")
    pBdr.append(bottom)
    pPr.append(pBdr)


def _bullet(doc: Document, text: str, indent: float = 0.2) -> None:
    p = doc.add_paragraph(style="List Bullet")
    _set_spacing(p, before=0, after=20)
    run = p.add_run(text)
    run.font.size = Pt(9.5)
    run.font.color.rgb = _DARK
    run.font.name = "Calibri"
    p.paragraph_format.left_indent = Inches(indent)


def _body(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    _set_spacing(p, before=0, after=30)
    run = p.add_run(text)
    run.font.size = Pt(9.5)
    run.font.color.rgb = _DARK
    run.font.name = "Calibri"


def _label_value(doc: Document, label: str, value: str) -> None:
    p = doc.add_paragraph()
    _set_spacing(p, before=0, after=20)
    r_label = p.add_run(f"{label}: ")
    r_label.bold = True
    r_label.font.size = Pt(9.5)
    r_label.font.color.rgb = _GREY
    r_label.font.name = "Calibri"
    r_val = p.add_run(value)
    r_val.font.size = Pt(9.5)
    r_val.font.color.rgb = _DARK
    r_val.font.name = "Calibri"


def _parse_improvements(report_md: str) -> dict:
    """Try to extract ImproveSuggestions JSON embedded in report or suggest text."""
    try:
        return extract_json_object(report_md)
    except (ValueError, Exception):
        return {}


def _unique_path(preferred: Path) -> Path:
    preferred.parent.mkdir(parents=True, exist_ok=True)
    if not preferred.exists():
        return preferred
    try:
        with preferred.open("a+b"):
            pass
        return preferred
    except OSError:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return preferred.with_name(f"{preferred.stem}_{stamp}.docx")


# ── Public API ─────────────────────────────────────────────────────────────────

def generate_updated_cv(
    original_cv_text: str,
    suggestions_or_report: str,
    output_path: str = "outputs/my_cv_updated.docx",
) -> Path:
    """
    Build a structured ATS-friendly DOCX.

    Parameters
    ----------
    original_cv_text:
        Raw text extracted from the candidate's PDF.
    suggestions_or_report:
        Either the raw JSON from improve_task or the full markdown report.
        The function tries to parse ImproveSuggestions from it; falls back to
        rendering the text as-is if parsing fails.
    output_path:
        Desired output path (.pdf suffix is replaced with .docx).
    """
    preferred = Path(output_path.replace(".pdf", ".docx"))
    target = _unique_path(preferred)

    # Parse improvements JSON if present
    raw = _parse_improvements(suggestions_or_report)
    rewritten: list[dict] = raw.get("rewritten_bullets", [])
    missing_skills: list[str] = raw.get("missing_skills", [])
    keywords: list[str] = raw.get("keywords_to_add", [])
    quick_wins: list[str] = raw.get("quick_wins", [])

    doc = Document()

    # ── Page margins ───────────────────────────────────────────────────────────
    for section in doc.sections:
        section.top_margin = Inches(0.65)
        section.bottom_margin = Inches(0.65)
        section.left_margin = Inches(0.85)
        section.right_margin = Inches(0.85)

    # ── Header: name + generated date ─────────────────────────────────────────
    title_p = doc.add_paragraph()
    _set_spacing(title_p, before=0, after=20)
    title_r = title_p.add_run("CV — AI Optimised")
    title_r.bold = True
    title_r.font.size = Pt(16)
    title_r.font.color.rgb = _BLUE
    title_r.font.name = "Calibri"

    meta_p = doc.add_paragraph()
    _set_spacing(meta_p, before=0, after=60)
    meta_r = meta_p.add_run(
        f"Generated by AI Job Matcher Agent · {datetime.now().strftime('%d/%m/%Y %H:%M')}"
    )
    meta_r.font.size = Pt(8.5)
    meta_r.font.color.rgb = _GREY
    meta_r.font.name = "Calibri"

    # ── Section 1: Original CV ─────────────────────────────────────────────────
    _heading(doc, "Original CV Content")
    cv_lines = [l.strip() for l in original_cv_text.splitlines() if l.strip()]
    for line in cv_lines[:80]:  # cap to avoid huge docs
        _body(doc, line)

    # ── Section 2: Rewritten Bullets ──────────────────────────────────────────
    if rewritten:
        _heading(doc, "Improved Experience Bullets")
        for item in rewritten:
            orig = item.get("original", "")
            improved = item.get("improved", "")
            if orig:
                p = doc.add_paragraph()
                _set_spacing(p, before=40, after=0)
                r = p.add_run("Before: ")
                r.bold = True
                r.font.size = Pt(9)
                r.font.color.rgb = _GREY
                r.font.name = "Calibri"
                p.add_run(orig).font.size = Pt(9)
            if improved:
                p = doc.add_paragraph()
                _set_spacing(p, before=0, after=40)
                r = p.add_run("After:  ")
                r.bold = True
                r.font.size = Pt(9)
                r.font.color.rgb = _BLUE
                r.font.name = "Calibri"
                rv = p.add_run(improved)
                rv.font.size = Pt(9)
                rv.font.color.rgb = _DARK

    # ── Section 3: Skills to Add ──────────────────────────────────────────────
    if missing_skills or keywords:
        _heading(doc, "Skills & Keywords to Add")
        if missing_skills:
            _label_value(doc, "Missing skills", ", ".join(missing_skills))
        if keywords:
            _label_value(doc, "Keywords for ATS", ", ".join(keywords))

    # ── Section 4: Quick Wins ─────────────────────────────────────────────────
    if quick_wins:
        _heading(doc, "Quick Wins — Action Items")
        for win in quick_wins:
            _bullet(doc, win)

    # ── Section 5: Notes ──────────────────────────────────────────────────────
    _heading(doc, "Notes")
    _body(
        doc,
        "This document was generated automatically by AI Job Matcher Agent. "
        "Review all suggestions before incorporating them into your official CV. "
        "Tailor each application individually for best ATS results."
    )

    # ── Write via temp file (avoid PermissionError if file is open) ───────────
    fd, tmp_name = tempfile.mkstemp(suffix=".docx", dir=str(target.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path))
        try:
            os.replace(tmp_path, target)
        except PermissionError:
            fallback = _unique_path(target.with_name(f"{target.stem}_new.docx"))
            os.replace(tmp_path, fallback)
            target = fallback
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return target
