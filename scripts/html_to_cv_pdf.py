#!/usr/bin/env python
"""Convert CV HTML to a text-selectable PDF for upload to hunt_job.

Usage:
    uv run python scripts/html_to_cv_pdf.py
    uv run python scripts/html_to_cv_pdf.py path/to/cv.html -o outputs/my_cv.pdf

Requires Chromium for Playwright (once):
    uv run playwright install chromium
"""
from __future__ import annotations

import argparse
from pathlib import Path

DEFAULT_HTML = Path("CV_TrinhThiNgocDiep_Vi.html")
DEFAULT_OUT = Path("outputs/CV_TrinhThiNgocDiep_Vi.pdf")


def html_to_pdf(html_path: Path, pdf_path: Path) -> Path:
    html_path = html_path.resolve()
    pdf_path = pdf_path.resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    if not html_path.is_file():
        raise FileNotFoundError(html_path)

    from playwright.sync_api import sync_playwright

    file_url = html_path.as_uri()

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(file_url, wait_until="networkidle")
        page.pdf(
            path=str(pdf_path),
            format="A4",
            print_background=True,
            margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
        )
        browser.close()

    return pdf_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert CV HTML to PDF")
    parser.add_argument(
        "html",
        nargs="?",
        default=str(DEFAULT_HTML),
        help="Path to HTML file",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=str(DEFAULT_OUT),
        help="Output PDF path",
    )
    args = parser.parse_args()

    out = html_to_pdf(Path(args.html), Path(args.output))
    print(f"Created: {out}")
    print("Upload this PDF in Streamlit — it has a real text layer (no OCR needed).")


if __name__ == "__main__":
    main()
