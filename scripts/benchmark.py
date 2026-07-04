#!/usr/bin/env python
"""Benchmark the JobMatcher crew over N runs and export charts.

Usage:
    uv run python scripts/benchmark.py --runs 3 --cv path/to/cv.pdf

Outputs (in ./outputs):
    - run_history.jsonl              (appended, shared with the app)
    - benchmark_summary.json         (aggregate stats for this benchmark)
    - benchmark_cost_per_run.png
    - benchmark_cumulative_cost.png
    - benchmark_tokens.png
    - benchmark_model_mix_savings.png

WARNING: each run performs real LLM + search API calls and costs money.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hunt_job.pipeline import run_pipeline  # noqa: E402
from hunt_job.utils.api_errors import QuotaExceededError, format_api_error  # noqa: E402
from hunt_job.utils.cv_parser import parse_cv  # noqa: E402
from hunt_job.utils.metrics import RunMetrics, log_run, summarize_usages  # noqa: E402

SMART_MODEL = os.getenv("MODEL", "anthropic/claude-sonnet-4-6")
CHEAP_MODEL = os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5")
OUTPUT_DIR = "outputs"

SAMPLE_CV = (
    "Senior AI Engineer with 4 years building LLM agents, CrewAI, LangGraph, "
    "RAG pipelines, Python, FastAPI, Docker, AWS. Led automation projects that "
    "cut manual work by 60%. MSc Computer Science."
)

# Prefer a real CV so profile cache hits and benchmark measures search/match only.
_DEFAULT_CV_CANDIDATES = (
    "CV_TrinhThiNgocDiep_Vi.txt",
    "outputs/CV_TrinhThiNgocDiep_Vi.pdf",
    "CV_TrinhThiNgocDiep_Vi.pdf",
)


def _resolve_cv_text(cv_path: str | None) -> str:
    if cv_path and os.path.exists(cv_path):
        if cv_path.lower().endswith(".txt"):
            with open(cv_path, encoding="utf-8") as f:
                return f.read().strip()
        return parse_cv(cv_path)
    for candidate in _DEFAULT_CV_CANDIDATES:
        if os.path.exists(candidate):
            print(f"[benchmark] using CV: {candidate}")
            if candidate.lower().endswith(".txt"):
                with open(candidate, encoding="utf-8") as f:
                    return f.read().strip()
            return parse_cv(candidate)
    print("[benchmark] no local CV found — using short SAMPLE_CV (profile cache miss each run)")
    return SAMPLE_CV


def run_once(cv_text: str, label: str) -> RunMetrics:
    start = time.perf_counter()
    result = run_pipeline(cv_text)
    elapsed = time.perf_counter() - start
    metrics = summarize_usages(
        result.usages,
        elapsed_seconds=elapsed,
        smart_model=SMART_MODEL,
        cheap_model=CHEAP_MODEL,
        label=label,
    )
    log_run(metrics)
    return metrics


def _save_bar(xs, ys, title, ylabel, path, color="#4C9AFF"):
    plt.figure(figsize=(8, 4.5))
    plt.bar([str(x) for x in xs], ys, color=color)
    plt.title(title)
    plt.xlabel("Run")
    plt.ylabel(ylabel)
    plt.tight_layout()
    plt.savefig(path, dpi=120)
    plt.close()


def export_charts(runs: list[RunMetrics]) -> None:
    idx = list(range(1, len(runs) + 1))
    costs = [r.cost_blended_usd for r in runs]

    _save_bar(idx, costs, "Chi phí ước tính theo từng lần chạy", "USD",
              os.path.join(OUTPUT_DIR, "benchmark_cost_per_run.png"))

    cumulative = []
    acc = 0.0
    for c in costs:
        acc += c
        cumulative.append(acc)
    plt.figure(figsize=(8, 4.5))
    plt.plot(idx, cumulative, marker="o", color="#36B37E")
    plt.title("Chi phí tích luỹ qua các lần chạy")
    plt.xlabel("Run")
    plt.ylabel("USD")
    plt.grid(True, alpha=0.3)
    plt.tight_layout()
    plt.savefig(os.path.join(OUTPUT_DIR, "benchmark_cumulative_cost.png"), dpi=120)
    plt.close()

    prompt = [r.prompt_tokens for r in runs]
    completion = [r.completion_tokens for r in runs]
    plt.figure(figsize=(8, 4.5))
    labels = [str(i) for i in idx]
    plt.bar(labels, prompt, label="prompt", color="#4C9AFF")
    plt.bar(labels, completion, bottom=prompt, label="completion", color="#FFAB00")
    plt.title("Cơ cấu token theo từng lần chạy")
    plt.xlabel("Run")
    plt.ylabel("Tokens")
    plt.legend()
    plt.tight_layout()
    plt.savefig(os.path.join(OUTPUT_DIR, "benchmark_tokens.png"), dpi=120)
    plt.close()

    avg_mix = sum(costs) / len(costs)
    avg_all_smart = sum(r.cost_all_smart_usd for r in runs) / len(runs)
    plt.figure(figsize=(6, 4.5))
    bars = plt.bar(
        ["1 tier (toàn Sonnet)", "Mix Sonnet+Haiku"],
        [avg_all_smart, avg_mix],
        color=["#FF5630", "#36B37E"],
    )
    saving = (1 - avg_mix / avg_all_smart) * 100 if avg_all_smart else 0
    plt.title(f"Tiết kiệm nhờ mix model: ~{saving:.0f}% / lần chạy")
    plt.ylabel("USD / run (trung bình)")
    for b, v in zip(bars, [avg_all_smart, avg_mix]):
        plt.text(b.get_x() + b.get_width() / 2, v, f"${v:.4f}",
                 ha="center", va="bottom")
    plt.tight_layout()
    plt.savefig(os.path.join(OUTPUT_DIR, "benchmark_model_mix_savings.png"), dpi=120)
    plt.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark JobMatcher crew")
    parser.add_argument("--runs", type=int, default=3, help="Number of runs")
    parser.add_argument("--cv", type=str, default=None, help="Path to a CV PDF")
    args = parser.parse_args()

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    cv_text = _resolve_cv_text(args.cv)
    if os.getenv("ANTHROPIC_BASE_URL"):
        print(
            "[benchmark] WARNING: proxy detected — each full run costs API credit. "
            f"Planning {args.runs} run(s). Use --runs 1 to save quota."
        )

    runs: list[RunMetrics] = []
    for i in range(1, args.runs + 1):
        print(f"=== Run {i}/{args.runs} ===")
        try:
            m = run_once(cv_text, label=f"benchmark_{i}")
        except QuotaExceededError as exc:
            print("\n=== QUOTA EXCEEDED — stopping benchmark ===")
            print(format_api_error(exc) or str(exc))
            if runs:
                print(f"(completed {len(runs)} run(s) before quota hit)")
            sys.exit(2)
        runs.append(m)
        print(
            f"  tokens={m.total_tokens:,} cost~${m.cost_blended_usd:.4f} "
            f"time={m.elapsed_seconds:.1f}s"
        )

    if not runs:
        print("No runs completed.")
        sys.exit(1)

    costs = [r.cost_blended_usd for r in runs]
    tokens = [r.total_tokens for r in runs]
    times = [r.elapsed_seconds for r in runs]
    summary = {
        "runs": len(runs),
        "cost_usd": {
            "total": round(sum(costs), 6),
            "avg": round(sum(costs) / len(costs), 6),
            "min": round(min(costs), 6),
            "max": round(max(costs), 6),
        },
        "tokens": {
            "avg": int(sum(tokens) / len(tokens)),
            "min": min(tokens),
            "max": max(tokens),
        },
        "elapsed_seconds": {
            "avg": round(sum(times) / len(times), 2),
            "min": min(times),
            "max": max(times),
        },
        "smart_model": SMART_MODEL,
        "cheap_model": CHEAP_MODEL,
    }
    with open(os.path.join(OUTPUT_DIR, "benchmark_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    export_charts(runs)
    print("\n=== Summary ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nCharts + summary saved to ./{OUTPUT_DIR}")


if __name__ == "__main__":
    main()
