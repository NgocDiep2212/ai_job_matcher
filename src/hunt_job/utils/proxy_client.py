"""HTTP helpers for third-party Anthropic-compatible proxies (e.g. gwai.cloud).

- Overrides User-Agent (gwai blocks ``Anthropic/Python …``).
- Throttles outbound calls to avoid Cloudflare 429 (Error 1015).
"""
from __future__ import annotations

import asyncio
import os
import threading
import time

import httpx
from crewai.llms.hooks.base import BaseInterceptor

_PROXY_USER_AGENT = "hunt-job/1.0"
_DEFAULT_MIN_INTERVAL = 12.0  # seconds between LLM calls (~5 req/min max)


class ProxyUserAgentInterceptor(BaseInterceptor[httpx.Request, httpx.Response]):
    """Neutral User-Agent + minimum spacing between API calls (sync & async)."""

    def __init__(self, min_interval_sec: float | None = None) -> None:
        self.min_interval = min_interval_sec or float(
            os.getenv("PROXY_MIN_REQUEST_INTERVAL", _DEFAULT_MIN_INTERVAL)
        )
        self._last_request = 0.0
        self._lock = threading.Lock()

    def _wait_sync(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    async def _wait_async(self) -> None:
        # Serialize spacing; release lock before await so other work can proceed
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_request)
            if wait <= 0:
                self._last_request = now
                return
        await asyncio.sleep(wait)
        with self._lock:
            self._last_request = time.monotonic()

    def on_outbound(self, message: httpx.Request) -> httpx.Request:
        self._wait_sync()
        message.headers["user-agent"] = _PROXY_USER_AGENT
        return message

    def on_inbound(self, message: httpx.Response) -> httpx.Response:
        return message

    async def aon_outbound(self, message: httpx.Request) -> httpx.Request:
        await self._wait_async()
        message.headers["user-agent"] = _PROXY_USER_AGENT
        return message

    async def aon_inbound(self, message: httpx.Response) -> httpx.Response:
        return message


def proxy_min_interval() -> float:
    return float(os.getenv("PROXY_MIN_REQUEST_INTERVAL", _DEFAULT_MIN_INTERVAL))
