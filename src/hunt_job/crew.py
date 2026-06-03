from dotenv import load_dotenv
load_dotenv()
import os
from typing import List

from crewai import Agent, Crew, Process, Task, LLM
from crewai.project import CrewBase, agent, after_kickoff, before_kickoff, crew, task
from crewai.agents.agent_builder.base_agent import BaseAgent

from hunt_job.tools.job_tools import job_search_tools
from hunt_job.guardrails import json_output_guardrail
from hunt_job.schemas import JobList, ImproveSuggestions
from hunt_job.utils.cv_parser import validate_cv_text
from hunt_job.utils.html_report import save_report_html
from hunt_job.utils.proxy_client import ProxyUserAgentInterceptor

# Third-party Anthropic-compatible proxy (e.g. gwai.cloud). Omit to use api.anthropic.com.
_ANTHROPIC_BASE_URL = os.getenv("ANTHROPIC_BASE_URL") or None
_USING_PROXY = bool(_ANTHROPIC_BASE_URL)

_LLM_COMMON: dict = {
    "api_key": os.getenv("ANTHROPIC_API_KEY"),
    # SDK retries 429 with backoff; proxy needs more patience than default (2)
    "max_retries": int(os.getenv("ANTHROPIC_MAX_RETRIES", "6" if _USING_PROXY else "2")),
}
if _USING_PROXY:
    _LLM_COMMON["base_url"] = _ANTHROPIC_BASE_URL
    # gwai blocks User-Agent "Anthropic/Python …" → 403 "Your request was blocked"
    _LLM_COMMON["interceptor"] = ProxyUserAgentInterceptor()
    # Cloudflare 429: space out calls + limit crew/agent retries
    _CREW_MAX_RPM = int(os.getenv("CREW_MAX_RPM", "2"))
    _AGENT_MAX_RETRY = 1
    # 6–8 searches + 12 link checks + reasoning iterations
    _RESEARCHER_MAX_ITER = 25
else:
    _CREW_MAX_RPM = int(os.getenv("CREW_MAX_RPM", "10"))
    _AGENT_MAX_RETRY = 2
    _RESEARCHER_MAX_ITER = 30


@CrewBase
class JobMatcherCrew:
    """AI Job Matcher Crew - tier model (Sonnet/Haiku) + structured output + token-optimized."""

    agents: List[BaseAgent]
    tasks: List[Task]

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    @before_kickoff
    def validate_inputs(self, inputs: dict) -> dict:
        cv_text = inputs.get("cv_text", "")
        ok, msg = validate_cv_text(cv_text)
        if not ok:
            raise ValueError(f"CV không hợp lệ — dừng crew để tránh tốn quota API. {msg}")
        return inputs

    @after_kickoff
    def export_html_report(self, result):
        report_md = result.raw
        try:
            with open("outputs/report.md", encoding="utf-8") as f:
                report_md = f.read()
        except OSError:
            pass
        usage = result.token_usage
        save_report_html(
            report_md,
            "outputs/report.html",
            metrics={
                "total_tokens": usage.total_tokens,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "cost_blended_usd": 0,
                "elapsed_seconds": 0,
            },
        )
        return result

    # "Smart" tier: reasoning-heavy work (web research + match scoring)
    llm_smart = LLM(
        model=os.getenv("MODEL", "anthropic/claude-sonnet-4-6"),
        temperature=0.4,
        max_tokens=4000,  # larger for 12-job JSON output
        **_LLM_COMMON,
    )

    # "Cheap" tier: deterministic extraction / formatting (Haiku ~10x cheaper)
    llm_cheap = LLM(
        model=os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5"),
        temperature=0.2,
        max_tokens=1500,
        **_LLM_COMMON,
    )

    # Same cheap model but a larger budget for the final consolidated report
    llm_report = LLM(
        model=os.getenv("MODEL_CHEAP", "anthropic/claude-haiku-4-5"),
        temperature=0.2,
        max_tokens=3500,  # larger for richer multi-section report
        **_LLM_COMMON,
    )

    @agent
    def job_researcher(self) -> Agent:
        return Agent(
            config=self.agents_config["job_researcher"],  # type: ignore[index]
            tools=job_search_tools,
            verbose=True,
            allow_delegation=False,
            llm=self.llm_smart,
            max_iter=_RESEARCHER_MAX_ITER,
            max_retry_limit=_AGENT_MAX_RETRY,
            max_rpm=_CREW_MAX_RPM,
            respect_context_window=True,
        )

    @agent
    def cv_analyzer(self) -> Agent:
        return Agent(
            config=self.agents_config["cv_analyzer"],  # type: ignore[index]
            verbose=True,
            allow_delegation=False,
            llm=self.llm_cheap,
            max_iter=3,
            max_retry_limit=_AGENT_MAX_RETRY,
            max_rpm=_CREW_MAX_RPM,
            respect_context_window=True,
        )

    @agent
    def job_matcher(self) -> Agent:
        return Agent(
            config=self.agents_config["job_matcher"],  # type: ignore[index]
            verbose=True,
            allow_delegation=False,
            llm=self.llm_smart,
            max_iter=4,
            max_retry_limit=_AGENT_MAX_RETRY,
            max_rpm=_CREW_MAX_RPM,
            respect_context_window=True,
        )

    @agent
    def cv_improver(self) -> Agent:
        return Agent(
            config=self.agents_config["cv_improver"],  # type: ignore[index]
            verbose=True,
            allow_delegation=False,
            llm=self.llm_cheap,
            max_iter=3,
            max_retry_limit=_AGENT_MAX_RETRY,
            max_rpm=_CREW_MAX_RPM,
            respect_context_window=True,
        )

    @agent
    def final_reporter(self) -> Agent:
        return Agent(
            config=self.agents_config["final_reporter"],  # type: ignore[index]
            verbose=True,
            allow_delegation=False,
            llm=self.llm_report,
            max_iter=3,
            max_retry_limit=_AGENT_MAX_RETRY,
            max_rpm=_CREW_MAX_RPM,
            respect_context_window=True,
        )

    @task
    def research_task(self) -> Task:
        return Task(
            config=self.tasks_config["research_task"],  # type: ignore[index]
            guardrail=json_output_guardrail(JobList, validate_links=True),
        )

    @task
    def analyze_task(self) -> Task:
        return Task(config=self.tasks_config["analyze_task"])  # type: ignore[index]

    @task
    def match_task(self) -> Task:
        return Task(config=self.tasks_config["match_task"])  # type: ignore[index]

    @task
    def improve_task(self) -> Task:
        return Task(
            config=self.tasks_config["improve_task"],  # type: ignore[index]
            guardrail=json_output_guardrail(ImproveSuggestions),
        )

    @task
    def report_task(self) -> Task:
        return Task(config=self.tasks_config["report_task"])  # type: ignore[index]

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=self.agents,
            tasks=self.tasks,
            process=Process.sequential,
            memory=False,
            cache=True,
            max_rpm=_CREW_MAX_RPM,
            verbose=True,
        )
