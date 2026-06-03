"""Parse JSON from LLM text (including ```json fenced blocks)."""
from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_FENCE_PATTERNS = (
    r"```json\s*([\s\S]*?)\s*```",
    r"```\s*([\s\S]*?)\s*```",
)


def extract_json_object(text: str) -> dict[str, Any]:
    """Return a JSON object parsed from plain or fenced LLM output."""
    stripped = text.strip()
    if not stripped:
        raise ValueError("Empty LLM output")

    try:
        parsed = json.loads(stripped, strict=False)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for pattern in _FENCE_PATTERNS:
        for match in re.findall(pattern, stripped, flags=re.IGNORECASE):
            try:
                parsed = json.loads(match.strip(), strict=False)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    brace = re.search(r"(\{[\s\S]*\})", stripped)
    if brace:
        parsed = json.loads(brace.group(1), strict=False)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("No valid JSON object found in LLM output")


def parse_model_from_llm(text: str, model: type[T]) -> T:
    """Parse and validate LLM text into a Pydantic model."""
    return model.model_validate(extract_json_object(text))
