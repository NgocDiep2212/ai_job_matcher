"""Track pipeline progress for the Streamlit UI (status file).

The pipeline calls write_pipeline_status directly after each stage — no CrewAI
event listener needed anymore.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hunt_job.utils.html_report import PIPELINE_STEPS

STATUS_FILE = Path("outputs/.pipeline_status.json")

PIPELINE_STAGE_COUNT = len(PIPELINE_STEPS)

TASK_ORDER = [tid for tid, _, _ in PIPELINE_STEPS]
TASK_LABELS = {tid: label for tid, label, _ in PIPELINE_STEPS}


def _default_status(*, running: bool = False) -> dict[str, Any]:
    steps = []
    for i, (tid, label, _) in enumerate(PIPELINE_STEPS):
        if running and i == 0:
            state = "running"
        else:
            state = "pending"
        steps.append({"id": tid, "label": label, "state": state})
    return {"running": running, "completed": 0, "steps": steps}


def write_pipeline_status(
    completed: int = 0,
    *,
    running: bool = False,
    error: bool = False,
    error_at: int | None = None,
) -> None:
    steps = []
    for i, (tid, label, _) in enumerate(PIPELINE_STEPS):
        if error and error_at is not None and i == error_at:
            state = "error"
        elif i < completed:
            state = "done"
        elif i == completed and running:
            state = "running"
        else:
            state = "pending"
        steps.append({"id": tid, "label": label, "state": state})
    payload = {
        "running": running,
        "completed": completed,
        "steps": steps,
    }
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def read_pipeline_status() -> dict[str, Any]:
    if not STATUS_FILE.is_file():
        return _default_status()
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _default_status()


def status_to_step_tuples(data: dict[str, Any]) -> list[tuple[str, str, str]]:
    steps = data.get("steps") or []
    if steps:
        return [(s["id"], s["label"], s["state"]) for s in steps]
    return [(tid, label, "pending") for tid, label, _ in PIPELINE_STEPS]
