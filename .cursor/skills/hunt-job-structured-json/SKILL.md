---
name: hunt-job-structured-json
description: Adds or fixes JSON structured outputs in hunt_job using Pydantic schemas and guardrails (not CrewAI output_json). Use when tasks need JSON, ValidationError json_invalid, fenced ```json blocks, or improving research_task/improve_task output.
---

# hunt_job — Structured JSON Outputs

## Project pattern (required)

CrewAI `output_json=` forces native structured parsing at **LLM call time**. Models often wrap JSON in ` ```json ` → `ValidationError: json_invalid`.

**Use guardrails instead:**

```python
from hunt_job.guardrails import json_output_guardrail
from hunt_job.schemas import JobList

@task
def research_task(self) -> Task:
    return Task(
        config=self.tasks_config["research_task"],
        guardrail=json_output_guardrail(JobList),
    )
```

## Add a new JSON task

1. Define model in `src/hunt_job/schemas.py`.
2. Add `guardrail=json_output_guardrail(YourModel)` on the `Task` in `crew.py`.
3. In `tasks.yaml`: state **raw JSON only, no markdown fences**; document exact keys.
4. Do **not** set `output_json` or `output_pydantic` unless you verify proxy supports native structured API.

## Parser

`utils/json_parse.py`:

- `extract_json_object(text)` — strips fences, finds `{...}`
- `parse_model_from_llm(text, Model)` — validate to Pydantic

Guardrail returns compact `model_dump_json()` for downstream context.

Guardrail signature must be `-> Tuple[bool, Any]` (CrewAI validates annotations; `tuple[bool, str]` fails).

## YAML hints

```yaml
expected_output: >
  A JSON object with keys: ...
  No markdown code fences.
```

Research format: `{"jobs": [ {...}, ... ]}` not a bare array.

## If guardrail keeps failing

- Tighten `expected_output` with a one-line JSON example.
- Lower temperature on cheap tier (already 0.2).
- Check agent backstory: "valid JSON only, no surrounding text".
