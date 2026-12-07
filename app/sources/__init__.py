"""Collector registry. To add a source: write a Collector, register it here,
add a block under `sources:` in config.yaml, add a fixture test."""
from __future__ import annotations

import sqlite3
from typing import Optional

import httpx

from ..config import Config
from ..db import utcnow
from ..ingest import record_run, store_jobs
from .adzuna import Adzuna
from .base import Collector
from .json_apis import Arbeitnow, Himalayas, Jobicy, RemoteOK, Remotive, WorkingNomads
from .rss import GenericRss, WeWorkRemotely

COLLECTORS: dict[str, Collector] = {c.key: c for c in [
    WeWorkRemotely(),
    Remotive(),
    RemoteOK(),
    Jobicy(),
    Himalayas(),
    Arbeitnow(),
    WorkingNomads(),
    GenericRss("problogger", "ProBlogger Job Board", "Public RSS feed of writing jobs."),
    GenericRss("custom_rss", "Custom RSS feeds", "Feeds you added yourself; check each site's terms."),
    Adzuna(),
]}


def run_collectors(conn: sqlite3.Connection, cfg: Config, only: Optional[str] = None,
                   client: Optional[httpx.Client] = None) -> dict[str, dict]:
    """Run every enabled collector. One failing source never stops the others."""
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True,
                                    headers={"User-Agent": cfg.app.user_agent, "Accept": "*/*"})
    results: dict[str, dict] = {}
    try:
        for key, col in COLLECTORS.items():
            if only and key != only:
                continue
            if not cfg.source_enabled(key):
                continue
            started = utcnow()
            try:
                jobs = col.collect(cfg, client)
                fetched, new = store_jobs(conn, cfg, key, jobs, default_mode=col.default_mode)
                record_run(conn, key, col.kind, col.label, started, fetched, new, None, note=col.attribution)
                results[key] = {"fetched": fetched, "new": new, "error": None}
            except Exception as exc:  # noqa: BLE001 - isolate each source
                record_run(conn, key, col.kind, col.label, started, 0, 0, f"{type(exc).__name__}: {exc}",
                           note=col.attribution)
                results[key] = {"fetched": 0, "new": 0, "error": str(exc)}
            conn.commit()
    finally:
        if own:
            client.close()
    return results
