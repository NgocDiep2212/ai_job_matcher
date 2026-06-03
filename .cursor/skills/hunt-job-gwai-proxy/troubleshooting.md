# gwai Proxy — Error Catalog

## Authentication

| Symptom | Cause | Fix |
|---------|--------|-----|
| `401 invalid x-api-key` | Key sent to `api.anthropic.com` or truncated key | Set `ANTHROPIC_BASE_URL=https://1gw.gwai.cloud`; copy full key from dashboard |
| Key length ~99 chars | Copy incomplete | Re-copy entire key (usually ~108 chars) |

## Permission / blocking

| Symptom | Cause | Fix |
|---------|--------|-----|
| `403 Your request was blocked` | Default Anthropic SDK User-Agent | Ensure `ProxyUserAgentInterceptor` in `crew.py` when proxy URL set |
| `403 model_not_allowed` | Model not on subscription | `GET /v1/models`; change `MODEL` / `MODEL_CHEAP` in `.env` |

## Billing / quota

| Symptom | Cause | Fix |
|---------|--------|-----|
| `402 billing_error` / `usage limit reached` | Hết credit trên dashboard gwai | Nạp credit hoặc đợi reset quota; không retry liên tục |

## Rate limit

| Symptom | Cause | Fix |
|---------|--------|-----|
| `429 Error 1015` Cloudflare | Burst of LLM calls + agent retries | Wait 30–60s; `PROXY_MIN_REQUEST_INTERVAL=15–18`; `CREW_MAX_RPM=1`; one Streamlit run at a time |
| `retry_after: 30` in body | Transient | SDK retries with backoff; don't start second run immediately |

## Diagnostic one-liner (project venv)

```powershell
cd hunt_job
$env:PYTHONPATH="src"
.venv\Scripts\python.exe -c "import os; from dotenv import load_dotenv; load_dotenv(); import httpx; h={'x-api-key':os.getenv('ANTHROPIC_API_KEY'),'anthropic-version':'2023-06-01','user-agent':'hunt-job/1.0'}; r=httpx.post(os.getenv('ANTHROPIC_BASE_URL').rstrip('/')+'/v1/messages', json={'model':'claude-haiku-4-5','max_tokens':5,'messages':[{'role':'user','content':'hi'}]}, headers=h); print(r.status_code, r.text[:200])"
```

Expect `200`. If `403` with default UA, interceptor is required (confirmed behavior).
