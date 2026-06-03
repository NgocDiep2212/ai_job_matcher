"""Track crew pipeline progress for Streamlit UI (file + event listener)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from crewai.events import BaseEventListener
from crewai.events.types.task_events import TaskCompletedEvent

from hunt_job.utils.html_report import PIPELINE_STEPS

STATUS_FILE = Path("outputs/.pipeline_status.json")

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


class PipelineProgressListener(BaseEventListener):
    """Update pipeline status file after each task completes."""

    def __init__(self, on_step: Callable[[int, str], None] | None = None):
        super().__init__()
        self._on_step = on_step
        self._completed = 0

    def setup_listeners(self, crewai_event_bus) -> None:
        @crewai_event_bus.on(TaskCompletedEvent)
        def _on_task_done(_source: Any, event: TaskCompletedEvent) -> None:
            name = (event.task_name or "").strip()
            idx = self._completed
            for i, tid in enumerate(TASK_ORDER):
                if tid in name or TASK_LABELS.get(tid, "") in name:
                    idx = i + 1
                    break
            else:
                idx = min(self._completed + 1, len(PIPELINE_STEPS))

            self._completed = idx
            write_pipeline_status(idx, running=idx < len(PIPELINE_STEPS))
            if self._on_step and idx <= len(PIPELINE_STEPS):
                label = PIPELINE_STEPS[min(idx - 1, len(PIPELINE_STEPS) - 1)][1]
                self._on_step(idx, label)
