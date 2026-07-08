#!/usr/bin/env python
import os
import time

from hunt_job.pipeline import run_pipeline
from hunt_job.utils.cv_parser import parse_cv, validate_cv_text
from hunt_job.utils.metrics import log_run, summarize_usages

SMART_MODEL = os.getenv("MODEL", "anthropic/claude-sonnet-4-6")
CHEAP_MODEL = os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5")


def run(
    cv_path: str = None,
    location: str = "Ho Chi Minh City, Vietnam",
    job_preferences: str = "No specific preferences",
):
    if cv_path and os.path.exists(cv_path):
        cv_text = parse_cv(cv_path)
        ok, msg = validate_cv_text(cv_text)
        if not ok:
            raise ValueError(msg)
    else:
        cv_text = "CV text will be provided from Streamlit or CLI input"

    start = time.perf_counter()
    result = run_pipeline(cv_text, location=location, job_preferences=job_preferences)
    elapsed = time.perf_counter() - start

    metrics = summarize_usages(
        result.usages,
        elapsed_seconds=elapsed,
        smart_model=SMART_MODEL,
        cheap_model=CHEAP_MODEL,
        label=os.path.basename(cv_path) if cv_path else "cli",
    )
    log_run(metrics)

    from dataclasses import asdict

    from hunt_job.utils.html_report import save_report_html

    save_report_html(result.report_md, "outputs/report.html", metrics=asdict(metrics))

    print(result.report_md)
    print("\n[output] outputs/report.html")
    print(
        f"\n[metrics] tokens={metrics.total_tokens:,} "
        f"cost=${metrics.cost_blended_usd:.4f} "
        f"time={metrics.elapsed_seconds:.1f}s"
    )
    return result


if __name__ == "__main__":
    run()
