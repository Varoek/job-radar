"""Normalise RawJob objects and store them with de-duplication."""
from __future__ import annotations

import sqlite3
from typing import Optional

from rapidfuzz import fuzz

from .config import Config
from .db import to_ts, utcnow
from .models import RawJob
from .textutil import (company_norm, detect_work_mode, html_to_text, match_market, norm, parse_salary,
                       title_norm)

FUZZY_TITLE_THRESHOLD = 92


def _canonical_key(title: str, company: str, place: str) -> str:
    return f"{title_norm(title)}|{company_norm(company)}|{norm(place)}"


def _find_fuzzy(conn: sqlite3.Connection, cnorm: str, city: Optional[str], tnorm: str) -> Optional[int]:
    if not cnorm:
        return None
    rows = conn.execute(
        "SELECT id, title FROM jobs WHERE company_norm=? AND IFNULL(city,'')=? ORDER BY id DESC LIMIT 50",
        (cnorm, city or ""),
    ).fetchall()
    for row in rows:
        if fuzz.token_sort_ratio(title_norm(row["title"]), tnorm) >= FUZZY_TITLE_THRESHOLD:
            return row["id"]
    return None


def store_jobs(conn: sqlite3.Connection, cfg: Config, source_key: str, jobs: list[RawJob],
               email_id: Optional[int] = None, default_mode: Optional[str] = None) -> tuple[int, int]:
    """Store jobs. Returns (fetched, new_jobs)."""
    now = utcnow()
    new_count = 0
    for raw in jobs:
        title = (raw.title or "").strip()
        if not title or not raw.external_id:
            continue
        seen = conn.execute(
            "SELECT id, job_id FROM job_sightings WHERE source_key=? AND external_id=?",
            (source_key, str(raw.external_id)),
        ).fetchone()
        if seen:
            conn.execute("UPDATE job_sightings SET seen_at=? WHERE id=?", (now, seen["id"]))
            conn.execute("UPDATE jobs SET last_seen_at=? WHERE id=?", (now, seen["job_id"]))
            continue

        description = html_to_text(raw.description)
        market, city, country = match_market(raw.location, cfg.markets)
        mode = raw.work_mode or detect_work_mode(raw.location, title) or default_mode
        if mode is None:
            mode = "onsite" if (city or country or raw.location) else "remote"
        sal = None
        if raw.salary_min is None and raw.salary_text:
            sal = parse_salary(raw.salary_text)
        smin = raw.salary_min if raw.salary_min is not None else (sal["min"] if sal else None)
        smax = raw.salary_max if raw.salary_max is not None else (sal["max"] if sal else smin)
        currency = raw.currency or (sal["currency"] if sal else None)
        period = raw.period or (sal["period"] if sal else None)
        thin = 1 if len(description) < cfg.rules.thin_description_chars else 0

        place = city or country or ("remote" if mode == "remote" else raw.location)
        key = _canonical_key(title, raw.company, place or "")
        cnorm = company_norm(raw.company)
        row = conn.execute("SELECT id, thin_data, description FROM jobs WHERE canonical_key=?", (key,)).fetchone()
        job_id = row["id"] if row else _find_fuzzy(conn, cnorm, city, title_norm(title))

        if job_id is None:
            cur = conn.execute(
                """INSERT INTO jobs(canonical_key,title,company,company_norm,location_raw,city,country,market,
                       work_mode,remote_region,description,url,posted_at,first_seen_at,last_seen_at,salary_text,
                       salary_min,salary_max,currency,period,tags,thin_data)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, title, raw.company.strip(), cnorm, raw.location.strip(), city, country, market, mode,
                 raw.remote_region.strip(), description, raw.url, to_ts(raw.posted_at), now, now, raw.salary_text,
                 smin, smax, currency, period, ", ".join(raw.tags[:15]), thin),
            )
            job_id = cur.lastrowid
            new_count += 1
        else:
            existing = conn.execute("SELECT thin_data, description, salary_min FROM jobs WHERE id=?", (job_id,)).fetchone()
            # A richer copy of a known job upgrades the stored one and triggers re-evaluation.
            if existing["thin_data"] and not thin and len(description) > len(existing["description"] or ""):
                conn.execute("UPDATE jobs SET description=?, thin_data=0, evaluated_at=NULL WHERE id=?",
                             (description, job_id))
            if existing["salary_min"] is None and smin is not None:
                conn.execute(
                    "UPDATE jobs SET salary_text=?, salary_min=?, salary_max=?, currency=?, period=?, evaluated_at=NULL WHERE id=?",
                    (raw.salary_text, smin, smax, currency, period, job_id))
            conn.execute("UPDATE jobs SET last_seen_at=? WHERE id=?", (now, job_id))

        conn.execute(
            """INSERT OR IGNORE INTO job_sightings(job_id,source_key,email_id,external_id,url,hint_profile,seen_at)
               VALUES(?,?,?,?,?,?,?)""",
            (job_id, source_key, email_id, str(raw.external_id), raw.url, raw.hint_profile, now),
        )
        # A new sighting can add a profile hint, so let the evaluator look again.
        if raw.hint_profile:
            conn.execute("UPDATE jobs SET evaluated_at=NULL WHERE id=?", (job_id,))
    return len(jobs), new_count


def record_run(conn: sqlite3.Connection, source_key: str, kind: str, label: str, started: str,
               fetched: int, new: int, error: Optional[str], note: Optional[str] = None,
               health: Optional[str] = None) -> None:
    now = utcnow()
    conn.execute("INSERT INTO source_runs(source_key,started_at,finished_at,fetched,new,error) VALUES(?,?,?,?,?,?)",
                 (source_key, started, now, fetched, new, error))
    conn.execute("INSERT OR IGNORE INTO sources(key,kind,label) VALUES(?,?,?)", (source_key, kind, label))
    if error:
        conn.execute(
            """UPDATE sources SET kind=?, label=?, last_run_at=?, last_error=?, last_fetched=0, last_new=0,
                   consecutive_failures=consecutive_failures+1, health=?, note=COALESCE(?,note) WHERE key=?""",
            (kind, label, now, error[:500], health or "error", note, source_key))
    else:
        conn.execute(
            """UPDATE sources SET kind=?, label=?, last_run_at=?, last_ok_at=?, last_error=NULL, last_fetched=?,
                   last_new=?, total_jobs=total_jobs+?, consecutive_failures=0, health=?, note=COALESCE(?,note)
               WHERE key=?""",
            (kind, label, now, now, fetched, new, new, health or ("ok" if fetched else "empty"), note, source_key))
