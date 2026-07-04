"""Versioned, TTL-aware file cache for CV-derived artifacts (profile, skills).

Cache key = SHA-256 of the CV text. Each record stores the prompt version it
was generated with; a version mismatch or an expired record counts as a miss,
so changing a prompt never serves stale, differently-shaped output.

Files live in outputs/cv_cache/ and persist across Streamlit sessions.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any

_CACHE_DIR = os.path.join("outputs", "cv_cache")

DEFAULT_TTL_DAYS = int(os.getenv("CV_CACHE_TTL_DAYS", "30"))


def get_cv_hash(cv_text: str) -> str:
    """Return a 16-char hex digest of the CV text — used as cache key."""
    return hashlib.sha256(cv_text.encode()).hexdigest()[:16]


def _cache_path(kind: str, cv_hash: str) -> str:
    return os.path.join(_CACHE_DIR, f"{kind}_{cv_hash}.json")


def load_cache(
    kind: str,
    cv_hash: str,
    *,
    version: str = "",
    ttl_days: int = DEFAULT_TTL_DAYS,
) -> dict[str, Any] | None:
    """Return the cached payload dict, or None on miss/version-mismatch/expiry."""
    path = _cache_path(kind, cv_hash)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
    except Exception:
        return None

    if version and record.get("version") != version:
        return None

    cached_at = record.get("cached_at", "")
    if ttl_days > 0 and cached_at:
        try:
            ts = datetime.fromisoformat(cached_at)
            if datetime.now(timezone.utc) - ts > timedelta(days=ttl_days):
                return None
        except ValueError:
            return None

    return record.get("payload")


def save_cache(kind: str, cv_hash: str, payload: dict[str, Any], *, version: str = "") -> None:
    """Persist a payload dict with version + timestamp metadata."""
    os.makedirs(_CACHE_DIR, exist_ok=True)
    with open(_cache_path(kind, cv_hash), "w", encoding="utf-8") as f:
        json.dump(
            {
                "cv_hash": cv_hash,
                "version": version,
                "cached_at": datetime.now(timezone.utc).isoformat(),
                "payload": payload,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
