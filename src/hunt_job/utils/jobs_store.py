"""SQLite store of jobs seen across runs.

Enables:
  - cross-run dedup ("new since last run" flag)
  - dead-link cache: never re-verify a URL that recently failed
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterable

DB_PATH = os.path.join("outputs", "jobs.db")

# Re-check dead links after this many days (postings occasionally come back)
DEAD_LINK_TTL_DAYS = int(os.getenv("DEAD_LINK_TTL_DAYS", "7"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    url_hash      TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    title         TEXT DEFAULT '',
    company       TEXT DEFAULT '',
    category      TEXT DEFAULT '',
    location      TEXT DEFAULT '',
    salary        TEXT DEFAULT '',
    posted_date   TEXT DEFAULT '',
    first_seen    TEXT NOT NULL,
    last_verified TEXT DEFAULT '',
    dead          INTEGER DEFAULT 0,
    dead_at       TEXT DEFAULT ''
);
"""


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().lower().encode()).hexdigest()[:20]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _conn(db_path: str = DB_PATH):
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    con = sqlite3.connect(db_path)
    try:
        con.execute(_SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


def known_dead_urls(urls: Iterable[str], db_path: str = DB_PATH) -> set[str]:
    """Subset of `urls` marked dead within DEAD_LINK_TTL_DAYS — safe to skip."""
    urls = list(urls)
    if not urls:
        return set()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=DEAD_LINK_TTL_DAYS)).isoformat()
    hashes = {_url_hash(u): u for u in urls}
    dead: set[str] = set()
    with _conn(db_path) as con:
        placeholders = ",".join("?" * len(hashes))
        rows = con.execute(
            f"SELECT url_hash FROM jobs WHERE dead=1 AND dead_at > ? AND url_hash IN ({placeholders})",
            [cutoff, *hashes.keys()],
        ).fetchall()
    for (h,) in rows:
        dead.add(hashes[h])
    return dead


def mark_dead(urls: Iterable[str], db_path: str = DB_PATH) -> None:
    now = _now()
    with _conn(db_path) as con:
        for url in urls:
            con.execute(
                """INSERT INTO jobs (url_hash, url, first_seen, dead, dead_at)
                   VALUES (?, ?, ?, 1, ?)
                   ON CONFLICT(url_hash) DO UPDATE SET dead=1, dead_at=excluded.dead_at""",
                (_url_hash(url), url, now, now),
            )


def seen_urls(urls: Iterable[str], db_path: str = DB_PATH) -> set[str]:
    """Subset of `urls` already recorded (alive) in a previous run."""
    urls = list(urls)
    if not urls:
        return set()
    hashes = {_url_hash(u): u for u in urls}
    seen: set[str] = set()
    with _conn(db_path) as con:
        placeholders = ",".join("?" * len(hashes))
        rows = con.execute(
            f"SELECT url_hash FROM jobs WHERE dead=0 AND url_hash IN ({placeholders})",
            list(hashes.keys()),
        ).fetchall()
    for (h,) in rows:
        seen.add(hashes[h])
    return seen


def record_jobs(jobs: Iterable, db_path: str = DB_PATH) -> None:
    """Upsert verified JobItem records (marks them alive)."""
    now = _now()
    with _conn(db_path) as con:
        for job in jobs:
            con.execute(
                """INSERT INTO jobs
                     (url_hash, url, title, company, category, location, salary,
                      posted_date, first_seen, last_verified, dead, dead_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')
                   ON CONFLICT(url_hash) DO UPDATE SET
                     title=excluded.title, company=excluded.company,
                     category=excluded.category, location=excluded.location,
                     salary=excluded.salary, posted_date=excluded.posted_date,
                     last_verified=excluded.last_verified, dead=0, dead_at=''""",
                (
                    _url_hash(job.link), job.link, job.title, job.company,
                    job.job_category, job.location, job.salary,
                    job.posted_date, now, now,
                ),
            )
