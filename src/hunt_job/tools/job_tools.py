"""Job search tools with link quality enforcement."""
from __future__ import annotations

import re
from typing import Type

import requests
from crewai.tools import BaseTool
from crewai_tools import SerperDevTool
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()

# Search-only: snippets from Serper already carry title/company/link.
# n_results=10 to get more candidates per query, allowing agent to select best 8.
search_tool = SerperDevTool(n_results=10)

# Trusted job-board domains — links not matching any of these are flagged.
_TRUSTED_DOMAINS: set[str] = {
    "itviec.com",
    "vietnamworks.com",
    "topcv.vn",
    "linkedin.com",
    "careers.google.com",
    "jobstreet.com",
    "glints.com",
    "careerbuilder.vn",
    "mywork.com.vn",
    "topdev.vn",
}

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)


class LinkCheckInput(BaseModel):
    url: str = Field(..., description="The job posting URL to check.")


class JobLinkCheckerTool(BaseTool):
    """Verify a job-posting URL is reachable (HTTP 2xx/3xx) and from a trusted domain."""

    name: str = "job_link_checker"
    description: str = (
        "Check whether a job-posting URL is reachable. "
        "Pass the exact URL returned by the search tool. "
        "Returns JSON: {valid: bool, status_code: int, trusted_domain: bool, message: str}. "
        "ONLY include jobs whose URLs this tool confirms as valid."
    )
    args_schema: Type[BaseModel] = LinkCheckInput

    def _run(self, url: str) -> str:  # noqa: D401
        import json

        if not _URL_RE.match(url):
            return json.dumps({"valid": False, "status_code": 0, "trusted_domain": False,
                               "message": "Malformed URL — not starting with http/https."})

        domain_ok = any(d in url for d in _TRUSTED_DOMAINS)
        try:
            resp = requests.head(
                url,
                timeout=8,
                allow_redirects=True,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0 Safari/537.36"
                    )
                },
            )
            ok = resp.status_code < 400
            return json.dumps({
                "valid": ok,
                "status_code": resp.status_code,
                "trusted_domain": domain_ok,
                "message": "OK" if ok else f"HTTP {resp.status_code}",
            })
        except requests.exceptions.Timeout:
            return json.dumps({"valid": False, "status_code": 0, "trusted_domain": domain_ok,
                               "message": "Timeout after 8s — exclude this link."})
        except requests.exceptions.RequestException as exc:
            return json.dumps({"valid": False, "status_code": 0, "trusted_domain": domain_ok,
                               "message": f"Request error: {exc}"})


link_checker_tool = JobLinkCheckerTool()

job_search_tools = [search_tool, link_checker_tool]
