---
name: hunt-job-gwai-proxy
description: Configures and debugs gwai.cloud (or similar) Anthropic-compatible API proxies for hunt_job. Use when setting ANTHROPIC_BASE_URL, fixing 401/403/429 errors, rate limits, model_not_allowed, or "Your request was blocked" from Cloudflare.
---

# hunt_job — gwai / Reseller Proxy

## Setup checklist

1. Copy `.env.example` → `.env` (never commit `.env`).
2. Set keys from **reseller dashboard**, not console.anthropic.com.
3. Required for gwai:

```env
ANTHROPIC_BASE_URL=https://1gw.gwai.cloud
ANTHROPIC_API_KEY=sk-ant-...
MODEL=anthropic/claude-sonnet-4-6
MODEL_CHEAP=anthropic/claude-haiku-4-5
PROXY_MIN_REQUEST_INTERVAL=12
CREW_MAX_RPM=2
ANTHROPIC_MAX_RETRIES=6
SERPER_API_KEY=...
```

4. Restart Streamlit after any `.env` change.

## Verify connectivity

```bash
# List models allowed for your key
curl -s -H "x-api-key: $ANTHROPIC_API_KEY" -H "anthropic-version: 2023-06-01" \
  https://1gw.gwai.cloud/v1/models | head -c 500
```

Allowed models for this project (typical): `claude-sonnet-4-6`, `claude-haiku-4-5`.

## Troubleshooting

See [troubleshooting.md](troubleshooting.md) for error → cause → fix table.

## Code touchpoints

| File | What it does |
|------|----------------|
| `src/hunt_job/crew.py` | Sets `base_url`, `ProxyUserAgentInterceptor`, proxy RPM/retries |
| `src/hunt_job/utils/proxy_client.py` | UA override + min interval between calls |

**Never remove** the interceptor when `ANTHROPIC_BASE_URL` is set — gwai returns 403 for `User-Agent: Anthropic/Python`.

## Tuning 429

Increase spacing, don't hammer Run:

```env
PROXY_MIN_REQUEST_INTERVAL=18
CREW_MAX_RPM=1
```

Wait 30–60s between failed runs before retrying.
