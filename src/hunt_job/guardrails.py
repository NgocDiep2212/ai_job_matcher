"""Task guardrails — validate JSON without forcing native structured-output API."""
import re
from typing import Any, Tuple

from pydantic import BaseModel

from hunt_job.utils.json_parse import parse_model_from_llm

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)

_TRUSTED_DOMAINS: tuple[str, ...] = (
    "itviec.com",
    "vietnamworks.com",
    "topcv.vn",
    "linkedin.com",
    "careers.google.com",
    "jobstreet.com",
    "glints.com",
    "careerbuilder.vn",
    "topdev.vn",
    "mywork.com.vn",
)


def _validate_job_links(jobs: list[dict]) -> list[str]:
    """Return list of warning strings for malformed/untrusted links."""
    warnings: list[str] = []
    for job in jobs:
        link = job.get("link", "")
        if not link:
            continue
        if not _URL_RE.match(link):
            warnings.append(f"Malformed URL: {link!r}")
        elif not any(d in link for d in _TRUSTED_DOMAINS):
            # Allow but note it — could be a legit board we haven't listed
            pass
    return warnings


def json_output_guardrail(model: type[BaseModel], validate_links: bool = False):
    """Factory: strip ```json fences, validate schema, optionally validate job links."""

    def _guardrail(result: Any) -> Tuple[bool, Any]:
        raw = getattr(result, "raw", None) or str(result)
        try:
            validated = parse_model_from_llm(raw, model)
        except Exception as exc:
            return (
                False,
                f"Output must be valid JSON matching the schema (no ```json fences). "
                f"Error: {exc}",
            )

        if validate_links and hasattr(validated, "jobs"):
            jobs = [j.model_dump() if hasattr(j, "model_dump") else j
                    for j in validated.jobs]
            warnings = _validate_job_links(jobs)
            if warnings:
                return (
                    False,
                    f"Some job links are invalid — fix before returning. "
                    f"Issues: {'; '.join(warnings[:5])}. "
                    f"Rules: only use EXACT URLs from the search tool, "
                    f"no fabricated or guessed links.",
                )

        return True, validated.model_dump_json()

    return _guardrail
