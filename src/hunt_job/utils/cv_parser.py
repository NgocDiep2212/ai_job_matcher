"""Parse CV PDFs to text for crew inputs (text layer + OCR for image PDFs)."""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
from typing import Tuple

import pdfplumber

# pdfminer logs a harmless WARNING for PDFs whose embedded fonts lack a FontBBox
# entry in the font descriptor. This is purely cosmetic — text extraction still
# works correctly. Suppress it to keep the console clean.
logging.getLogger("pdfminer").setLevel(logging.ERROR)

MIN_CV_ALNUM_CHARS = 150

# Windows default after winget: UB-Mannheim.TesseractOCR
_TESSERACT_CANDIDATES = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)


def _alnum_count(text: str) -> int:
    return sum(c.isalnum() for c in text)


def _configure_tesseract() -> bool:
    """Point pytesseract at tesseract.exe if found. Returns True if configured."""
    try:
        import pytesseract
    except ImportError:
        return False

    if shutil.which("tesseract"):
        return True

    for path in _TESSERACT_CANDIDATES:
        if os.path.isfile(path):
            pytesseract.pytesseract.tesseract_cmd = path
            return True

    env = os.getenv("TESSERACT_CMD")
    if env and os.path.isfile(env):
        pytesseract.pytesseract.tesseract_cmd = env
        return True

    return False


def _is_image_only_pdf(cv_path: str) -> bool:
    """True when PDF has no extractable text but has rendered content (scanned CV)."""
    try:
        with pdfplumber.open(cv_path) as pdf:
            if not pdf.pages:
                return False
            page = pdf.pages[0]
            char_count = len(page.chars or [])
            has_images = bool(page.images)
            text_len = len((page.extract_text() or "").strip())
            return char_count == 0 and text_len == 0 and has_images
    except Exception:
        return False


def _table_to_text(table: list) -> str:
    lines: list[str] = []
    for row in table or []:
        if not row:
            continue
        cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
        if cells:
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _parse_with_pdfplumber(cv_path: str) -> str:
    parts: list[str] = []
    with pdfplumber.open(cv_path) as pdf:
        for page_num, page in enumerate(pdf.pages, 1):
            page_text = (page.extract_text(x_tolerance=2, y_tolerance=2) or "").strip()
            if page_text:
                parts.append(f"--- Page {page_num} ---\n{page_text}")

            if _alnum_count(page_text) < 80:
                for table in page.extract_tables() or []:
                    table_text = _table_to_text(table)
                    if _alnum_count(table_text) >= 40:
                        parts.append(
                            f"--- Page {page_num} (table) ---\n{table_text}"
                        )
    return "\n\n".join(parts).strip()


def _parse_with_ocr(cv_path: str) -> str:
    """OCR for image-only PDFs (PyMuPDF render + Tesseract). No Poppler required."""
    if not _configure_tesseract():
        raise ValueError(
            "PDF này là file ảnh (không có lớp text). Cần cài Tesseract OCR:\n"
            "  winget install UB-Mannheim.TesseractOCR\n"
            "hoặc đặt biến môi trường TESSERACT_CMD=đường_dẫn\\tesseract.exe\n"
            "Hoặc dán nội dung CV trực tiếp trong Streamlit."
        )

    import fitz
    import pytesseract
    from PIL import Image

    parts: list[str] = []
    doc = fitz.open(cv_path)
    try:
        for page_num, page in enumerate(doc, 1):
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            try:
                text = pytesseract.image_to_string(img, lang="vie+eng")
            except pytesseract.TesseractError:
                text = pytesseract.image_to_string(img, lang="eng")
            text = (text or "").strip()
            if text:
                parts.append(f"--- Page {page_num} (OCR) ---\n{text}")
    finally:
        doc.close()

    return "\n\n".join(parts).strip()


def validate_cv_text(cv_text: str) -> Tuple[bool, str]:
    if not cv_text or not cv_text.strip():
        return False, "CV trống sau khi parse."

    if cv_text.startswith("Lỗi khi parse CV:") or cv_text.startswith("Không thể trích xuất"):
        return False, cv_text

    if _alnum_count(cv_text) < MIN_CV_ALNUM_CHARS:
        hint = (
            "PDF có thể là ảnh scan — cài Tesseract (winget install UB-Mannheim.TesseractOCR) "
            "hoặc dán text CV trong Streamlit."
            if "Tesseract" not in cv_text
            else ""
        )
        return (
            False,
            f"CV chỉ có {_alnum_count(cv_text)} ký tự hữu ích (cần ≥{MIN_CV_ALNUM_CHARS}). {hint}".strip(),
        )

    return True, ""


def parse_cv(cv_path: str) -> str:
    """Parse CV PDF: text layer first, then OCR for image-only PDFs."""
    try:
        text = _parse_with_pdfplumber(cv_path)
        ok, _ = validate_cv_text(text)

        if not ok and _is_image_only_pdf(cv_path):
            text = _parse_with_ocr(cv_path)
        elif not ok:
            # Last resort: unstructured (needs Tesseract for scans anyway)
            try:
                from unstructured.partition.pdf import partition_pdf

                elements = partition_pdf(filename=cv_path, strategy="auto")
                chunks = [el.text.strip() for el in elements if getattr(el, "text", None)]
                text = "\n\n".join(c for c in chunks if c)
            except Exception:
                pass

    except ValueError:
        raise
    except Exception as e:
        return f"Lỗi khi parse CV: {e}"

    ok, msg = validate_cv_text(text)
    if not ok:
        return msg

    return text.strip()
