"""Date-filtered Serper search tool for the fallback research agent.

Link verification is intentionally NOT a tool anymore: routing every URL check
through the agent cost a full LLM round trip per link. It now runs as a
parallel code step in hunt_job.steps.verify.
"""
from __future__ import annotations

import os
from typing import Type

import requests
from crewai.tools import BaseTool
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()


class SerperSearchInput(BaseModel):
    query: str = Field(..., description="Search query string")


class DateAwareSerperTool(BaseTool):
    """Search Google via Serper API, returning only results from the past 30 days.

    Replaces SerperDevTool to add the `tbs` (time-based search) parameter,
    ensuring job results are fresh and not months-old postings.
    """

    name: str = "job_search"
    description: str = (
        "Search for job postings on the web. "
        "Returns only results posted in the past 30 days. "
        "Input: a search query string. Use the site: operator to target specific job boards."
    )
    args_schema: Type[BaseModel] = SerperSearchInput
    n_results: int = 10
    tbs: str = "qdr:m"  # past month — change to "qdr:w" for past week

    def _run(self, query: str) -> str:
        payload = {
            "q": query,
            "num": self.n_results,
            "tbs": self.tbs,
        }
        headers = {
            "X-API-KEY": os.environ["SERPER_API_KEY"],
            "Content-Type": "application/json",
        }
        try:
            resp = requests.post(
                "https://google.serper.dev/search",
                json=payload,
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        except requests.exceptions.RequestException as exc:
            return f"Search failed: {exc}"

        data = resp.json()
        results = data.get("organic", [])
        if not results:
            return "No results found for this query in the past 30 days."

        return "\n\n".join(
            f"Title: {r.get('title', '')}\n"
            f"Link: {r.get('link', '')}\n"
            f"Date: {r.get('date', 'unknown')}\n"
            f"Snippet: {r.get('snippet', '')}"
            for r in results
        )


search_tool = DateAwareSerperTool(n_results=10, tbs="qdr:m")
