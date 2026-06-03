# Cursor — hunt_job

Project-specific rules and skills for the **AI Job Matcher** CrewAI app, plus upstream CrewAI skills from [crewAIInc/skills](https://github.com/crewAIInc/skills).

## Project rules (`.cursor/rules/`)

| Rule | Scope | Purpose |
|------|--------|---------|
| `hunt-job-core.mdc` | Always | Layout, commands, do-nots |
| `hunt-job-gwai-proxy.mdc` | crew, .env, streamlit | gwai URL, 401/403/429 fixes |
| `hunt-job-crew-patterns.mdc` | `src/hunt_job/**` | Agents, guardrails, YAML sync |
| `hunt-job-token-cost.mdc` | crew, yaml, metrics | Token/cost defaults |

## Project skills (`.cursor/skills/`)

| Skill | Use when |
|-------|----------|
| **hunt-job-gwai-proxy** | Reseller proxy, `ANTHROPIC_BASE_URL`, blocked/rate-limit errors |
| **hunt-job-structured-json** | JSON tasks, `json_invalid`, ` ```json ` fences |
| **hunt-job-operations** | Run Streamlit, benchmark, add agents/tasks |

### Generic CrewAI skills (same folder)

- **getting-started** — scaffolding, `@CrewBase`, Flow vs Crew
- **design-agent** — role/goal/backstory, tools, LLM
- **design-task** — descriptions, context, guardrails (see **hunt-job-structured-json** for this repo’s JSON pattern)
- **ask-docs** — live CrewAI docs lookup

## Quick troubleshooting

1. **401** → set `ANTHROPIC_BASE_URL` for reseller keys  
2. **403 blocked** → keep `ProxyUserAgentInterceptor`  
3. **429** → wait 30s+, increase `PROXY_MIN_REQUEST_INTERVAL`  
4. **json_invalid** → use `guardrail=json_output_guardrail(...)`, not `output_json`  
5. **KeyError on crew build** → YAML key missing for `@agent` / `@task`

See `hunt-job-gwai-proxy/troubleshooting.md` for full error table.
