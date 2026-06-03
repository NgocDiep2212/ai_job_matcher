---
name: hunt-job-operations
description: Runs, benchmarks, and extends the hunt_job CrewAI job matcher (Streamlit, metrics, agents). Use when running the app, adding agents/tasks, optimizing tokens, or debugging crew kickoff failures.
---

# hunt_job — Operations

## Run

```bash
uv sync
uv run streamlit run streamlit_app.py
# or
uv run python -m hunt_job.main --  # via crewai run / hunt_job script
```

Upload PDF CV → Run. Output: `outputs/report.md`, metrics in UI + `outputs/run_history.jsonl`.

## Benchmark (costs API credits)

```bash
uv run python scripts/benchmark.py --runs 3
# optional: --cv path/to/cv.pdf
```

Writes PNG charts + `outputs/benchmark_summary.json`.

## Architecture

5 agents, 5 tasks, `Process.sequential`:

1. **research** (Sonnet + Serper) → job list JSON
2. **analyze** (Haiku) → CV skills matrix
3. **match** (Sonnet) → score table
4. **improve** (Haiku) → CV suggestions JSON
5. **report** (Haiku) → `outputs/report.md`

## Extend safely

| Change | Files |
|--------|--------|
| New agent | `agents.yaml` + `@agent` in `crew.py` |
| New task | `tasks.yaml` + `@task`; wire `context:` deps |
| New tool | `tools/job_tools.py`; assign to agent only |
| JSON output | `schemas.py` + `guardrails.py` |

Sync YAML keys ↔ Python method names. No orphan `@agent`/`@task` without YAML entry.

## Metrics API

```python
from hunt_job.utils.metrics import summarize_run, log_run

metrics = summarize_run(result.token_usage, elapsed_seconds=t, smart_fraction=0.5)
log_run(metrics)
```

## Related skills

- Proxy issues → `hunt-job-gwai-proxy`
- JSON validation → `hunt-job-structured-json`
- Generic CrewAI → `getting-started`, `design-agent`, `design-task` (in `.cursor/skills/`)

## Pre-flight before large changes

```bash
uv run python -c "import crewai; print(crewai.__version__)"
$env:PYTHONPATH="src"; uv run python -c "from hunt_job.crew import JobMatcherCrew; c=JobMatcherCrew().crew(); print(len(c.agents), len(c.tasks))"
```

Expect `5 5`.
