#!/usr/bin/env python
import os
import time

from hunt_job.crew import JobMatcherCrew
from hunt_job.utils.cv_parser import parse_cv, validate_cv_text
from hunt_job.utils.metrics import log_run, summarize_run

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
        cv_text = "CV text sẽ được truyền từ Streamlit hoặc input"

    inputs = {"cv_text": cv_text, "location": location, "job_preferences": job_preferences}
    start = time.perf_counter()
    result = JobMatcherCrew().crew().kickoff(inputs=inputs)
    elapsed = time.perf_counter() - start

    metrics = summarize_run(
        result.token_usage,
        elapsed_seconds=elapsed,
        smart_model=SMART_MODEL,
        cheap_model=CHEAP_MODEL,
        label=os.path.basename(cv_path) if cv_path else "cli",
    )
    log_run(metrics)

    from dataclasses import asdict

    from hunt_job.utils.html_report import save_report_html

    report_md = result.raw
    try:
        with open("outputs/report.md", encoding="utf-8") as f:
            report_md = f.read()
    except OSError:
        pass
    save_report_html(report_md, "outputs/report.html", metrics=asdict(metrics))

    print(result.raw)
    print("\n[output] outputs/report.html")
    print(
        f"\n[metrics] tokens={metrics.total_tokens:,} "
        f"cost~${metrics.cost_blended_usd:.4f} "
        f"time={metrics.elapsed_seconds:.1f}s"
    )
    return result


if __name__ == "__main__":
    run()
