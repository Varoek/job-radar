"""AI grading through OpenRouter (OpenAI-compatible chat completions).

Grading only: the model scores a job that already passed the rule filter.
Guarantees:
  * a daily cap on calls (config ai.daily_cap_calls) - grading stops at the cap
  * every call is logged with tokens and an estimated cost
  * personal data is stripped from everything sent
  * strict JSON validated with pydantic, with retries; on failure the job keeps
    its rule-based score
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from pydantic import BaseModel, ValidationError, field_validator

from .config import Config
from .db import jdump, kv_set, to_ts, utcnow
from .pii import strip_pii


class Grade(BaseModel):
    score: int
    track: str = ""
    work_mode: str = "unknown"
    city: Optional[str] = None
    country: Optional[str] = None
    remote_eligible_from_indonesia: str = "unknown"
    seniority_match: str = "unknown"
    role_family: str = ""
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    currency: Optional[str] = None
    period: Optional[str] = None
    below_minimum: bool = False
    visa_flags: list[str] = []
    reason: str = ""
    red_flags: list[str] = []
    best_cv_version: Optional[str] = None

    @field_validator("score", mode="before")
    @classmethod
    def _score(cls, v: Any) -> int:
        return max(0, min(100, int(round(float(v)))))

    @field_validator("visa_flags", "red_flags", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str]:
        if v is None or v == "":
            return []
        if isinstance(v, str):
            return [v]
        return [str(x) for x in v if str(x).strip()]

    @field_validator("work_mode", "remote_eligible_from_indonesia", "seniority_match", mode="before")
    @classmethod
    def _lower(cls, v: Any) -> str:
        return str(v or "unknown").strip().lower()

    @field_validator("salary_min", "salary_max", mode="before")
    @classmethod
    def _num(cls, v: Any) -> Optional[float]:
        if v in (None, "", "null", "unknown"):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, v: Any) -> str:
        return str(v or "").strip()[:300]

    @field_validator("below_minimum", mode="before")
    @classmethod
    def _bool(cls, v: Any) -> bool:
        if isinstance(v, str):
            return v.strip().lower() in ("true", "yes", "1")
        return bool(v)


SYSTEM_PROMPT = """You grade one job post for one candidate. You only grade; you never rewrite anything.
Return ONLY one JSON object, no markdown, with exactly these keys:
{"score": 0-100 integer (fit for THIS candidate and track),
 "track": "career" or "side",
 "work_mode": "remote" | "hybrid" | "on-site" | "unknown",
 "city": string or null, "country": string or null,
 "remote_eligible_from_indonesia": "yes" | "no" | "unknown",
 "seniority_match": "below" | "match" | "above" | "unknown",
 "role_family": the best matching target role family name, or "",
 "salary_min": number or null, "salary_max": number or null, "currency": ISO code or null,
 "period": "hour" | "day" | "week" | "month" | "year" | null,
 "below_minimum": true only if a stated salary is below the candidate's minimum, else false,
 "visa_flags": list drawn from ["citizens/PR only", "sponsorship offered", "local candidates only"],
 "reason": one short sentence,
 "red_flags": list of short strings (scam signs, unpaid tests, commission-only, vague employer...),
 "best_cv_version": one of the candidate's CV version keys, or null}
Rules: a missing salary must NOT lower the score. Judge only from the text given; use "unknown" or null
rather than guessing. Score 80+ = strong match worth applying today, 60-79 = worth a look, below 40 = poor."""


class GraderConfigError(RuntimeError):
    """The API rejected the request for a reason retrying cannot fix (bad key, no credit, unknown model)."""


CONFIG_ERROR_STATUS = {401: "API key rejected", 402: "no credit left on the OpenRouter account or key",
                       403: "request forbidden for this key", 404: "model not found - check ai.model"}


def api_key(cfg: Config) -> str:
    return os.environ.get(cfg.ai.api_key_env, "").strip()


def calls_today(conn: sqlite3.Connection, cfg: Config) -> int:
    local_midnight = datetime.now(cfg.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    start = to_ts(local_midnight.astimezone(timezone.utc))
    return conn.execute("SELECT COUNT(*) c FROM ai_calls WHERE created_at >= ?", (start,)).fetchone()["c"]


def cost_this_month(conn: sqlite3.Connection, cfg: Config) -> tuple[int, float]:
    first = datetime.now(cfg.tz).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute("SELECT COUNT(*) c, IFNULL(SUM(est_cost_usd),0) s FROM ai_calls WHERE created_at >= ?",
                       (to_ts(first.astimezone(timezone.utc)),)).fetchone()
    return row["c"], round(row["s"], 4)


def build_messages(cfg: Config, job: sqlite3.Row, profile_key: str, track_key: str) -> list[dict]:
    profile = cfg.profiles[profile_key]
    track = profile.tracks[track_key]
    names, extra = cfg.pii.names, cfg.pii.extra_terms
    families = "; ".join(f"{f.name} ({f.priority})" for f in track.role_families)
    minimums = ", ".join(f"{k}: {v:,.0f}/month" for k, v in track.salary_min.items()) or "none"
    cvs = ", ".join(f"{c.key} = {c.label}" for c in profile.cv_versions) or "none"
    cv_excerpt = ""
    if profile.cv_versions:
        raw = cfg.cv_text(profile_key, profile.cv_versions[0].key)
        if raw and "PLACEHOLDER" not in raw and not raw.startswith("[CV file not found"):
            cv_excerpt = strip_pii(raw, names, extra)[:1500]
    candidate = (
        f"Candidate summary: {strip_pii(profile.summary, names, extra)}\n"
        f"Track: {track.label} ({track.kind})\n"
        f"Target role families, best first: {families}\n"
        f"Accepted work modes: {', '.join(track.modes)}; on-site markets: {', '.join(track.markets) or 'none'}\n"
        f"Lives in Indonesia; remote jobs must be workable from Indonesia.\n"
        f"Walk-away monthly minimums (market currency; 'remote' is USD): {minimums}\n"
        f"CV version keys: {cvs}\n"
        + (f"CV excerpt (anonymised):\n{cv_excerpt}\n" if cv_excerpt else "")
    )
    description = (job["description"] or "")[: cfg.ai.max_description_chars]
    post = (
        f"Title: {job['title']}\nCompany: {job['company'] or 'unknown'}\n"
        f"Location: {job['location_raw'] or job['remote_region'] or 'not stated'}\n"
        f"Work mode (from source): {job['work_mode'] or 'unknown'}\n"
        f"Remote region (from source): {job['remote_region'] or 'not stated'}\n"
        f"Salary (from source): {job['salary_text'] or 'not stated'}\n"
        f"Description:\n{description or '(no description available - title only)'}"
    )
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"CANDIDATE\n{candidate}\nJOB POST\n{post}"}]


def _extract_json(content: str) -> dict:
    content = (content or "").strip()
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I)
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(content[start:end + 1])


def _log_call(conn: sqlite3.Connection, cfg: Config, eval_id: int, usage: dict, latency_ms: int, status: str,
              attempt: int, error: Optional[str], prompt_chars: int) -> None:
    p_tok = int(usage.get("prompt_tokens") or prompt_chars // 4)
    c_tok = int(usage.get("completion_tokens") or 0)
    cost = p_tok / 1e6 * cfg.ai.price_in_per_mtok_usd + c_tok / 1e6 * cfg.ai.price_out_per_mtok_usd
    conn.execute(
        """INSERT INTO ai_calls(evaluation_id,model,prompt_tokens,completion_tokens,est_cost_usd,latency_ms,status,
               attempt,error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (eval_id, cfg.ai.model, p_tok, c_tok, round(cost, 6), latency_ms, status, attempt,
         (error or "")[:300] or None, utcnow()))


def grade_one(conn: sqlite3.Connection, cfg: Config, client: httpx.Client, eval_id: int, job: sqlite3.Row,
              profile_key: str, track_key: str) -> Optional[Grade]:
    """Call the model (with retries). Returns a Grade or None. Every attempt is logged."""
    messages = build_messages(cfg, job, profile_key, track_key)
    prompt_chars = sum(len(m["content"]) for m in messages)
    for attempt in range(1, cfg.ai.max_retries + 2):
        if calls_today(conn, cfg) >= cfg.ai.daily_cap_calls:
            return None
        payload: dict[str, Any] = {"model": cfg.ai.model, "messages": messages, "temperature": 0.1,
                                   "max_tokens": 500, "response_format": {"type": "json_object"}}
        if cfg.ai.provider:
            payload["provider"] = cfg.ai.provider
        started = time.monotonic()
        usage: dict = {}
        try:
            resp = client.post(f"{cfg.ai.base_url.rstrip('/')}/chat/completions", json=payload,
                               headers={"Authorization": f"Bearer {api_key(cfg)}",
                                        "X-Title": "Job Radar (self-hosted)"})
            latency = int((time.monotonic() - started) * 1000)
            resp.raise_for_status()
            data = resp.json()
            usage = data.get("usage") or {}
            content = data["choices"][0]["message"]["content"]
            grade = Grade.model_validate(_extract_json(content))
            _log_call(conn, cfg, eval_id, usage, latency, "ok", attempt, None, prompt_chars)
            conn.commit()
            return grade
        except (ValueError, ValidationError, KeyError, IndexError, TypeError) as exc:
            latency = int((time.monotonic() - started) * 1000)
            _log_call(conn, cfg, eval_id, usage, latency, "invalid_json", attempt, str(exc), prompt_chars)
            messages = messages[:2] + [{"role": "user", "content":
                                        "Your last reply was not valid. Reply with ONLY the JSON object, all keys present."}]
        except httpx.HTTPError as exc:
            latency = int((time.monotonic() - started) * 1000)
            _log_call(conn, cfg, eval_id, usage, latency, "http_error", attempt, f"{type(exc).__name__}: {exc}", prompt_chars)
            code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            if code in CONFIG_ERROR_STATUS:
                conn.commit()
                raise GraderConfigError(f"HTTP {code}: {CONFIG_ERROR_STATUS[code]}") from exc
            time.sleep(min(2 * attempt, 6) if not os.environ.get("JOBRADAR_TESTING") else 0)
        conn.commit()
    return None


def apply_grade(conn: sqlite3.Connection, cfg: Config, ev: sqlite3.Row, job: sqlite3.Row, grade: Grade) -> None:
    profile = cfg.profiles[ev["profile_key"]]
    cv_keys = {c.key for c in profile.cv_versions}
    best_cv = grade.best_cv_version if grade.best_cv_version in cv_keys else None
    below = 1 if (ev["below_minimum"] or grade.below_minimum) else 0
    hidden, hidden_reason = ev["hidden"], ev["hidden_reason"]
    elig = ev["remote_eligible"]
    if ev["inbox"] == "remote" and grade.remote_eligible_from_indonesia in ("yes", "no"):
        elig = grade.remote_eligible_from_indonesia
        if elig == "no":
            hidden, hidden_reason = 1, "AI: not workable from Indonesia"
    conn.execute(
        """UPDATE evaluations SET ai_status='ok', ai_score=?, final_score=?, seniority_match=?, visa_flags=?,
               reason=?, red_flags=?, best_cv_version=?, below_minimum=?, remote_eligible=?, hidden=?,
               hidden_reason=?, graded_at=? WHERE id=?""",
        (grade.score, grade.score, grade.seniority_match, jdump(grade.visa_flags), grade.reason,
         jdump(grade.red_flags), best_cv, below, elig, hidden, hidden_reason, utcnow(), ev["id"]))
    if job["salary_min"] is None and grade.salary_min and grade.currency:
        conn.execute("UPDATE jobs SET salary_min=?, salary_max=?, currency=?, period=?, salary_text=? WHERE id=?",
                     (grade.salary_min, grade.salary_max or grade.salary_min, grade.currency.upper(), grade.period,
                      f"{grade.currency.upper()} {grade.salary_min:,.0f}-{(grade.salary_max or grade.salary_min):,.0f} "
                      f"per {grade.period or 'period'} (AI-extracted)", job["id"]))


def grade_pending(conn: sqlite3.Connection, cfg: Config, client: Optional[httpx.Client] = None) -> dict:
    """Grade pending evaluations, best rule score first, until the per-run or daily cap."""
    stats = {"graded": 0, "failed": 0, "skipped_thin": 0, "skipped_low": 0, "capped": False, "disabled": False,
             "config_error": None}
    if not cfg.ai.enabled or not api_key(cfg):
        stats["disabled"] = True
        return stats
    # jobs that failed on an earlier day get one more chance
    local_midnight = datetime.now(cfg.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    conn.execute(
        """UPDATE evaluations SET ai_status='pending' WHERE ai_status='failed' AND id NOT IN
               (SELECT evaluation_id FROM ai_calls WHERE created_at >= ?)""",
        (to_ts(local_midnight.astimezone(timezone.utc)),))
    rows = conn.execute(
        """SELECT e.id FROM evaluations e WHERE e.status='pass' AND e.ai_status='pending' AND e.hidden=0
           ORDER BY e.rule_score DESC, e.id DESC LIMIT 500""").fetchall()
    own = client is None
    client = client or httpx.Client(timeout=cfg.ai.timeout_seconds)
    try:
        for row in rows:
            ev = conn.execute("SELECT * FROM evaluations WHERE id=?", (row["id"],)).fetchone()
            job = conn.execute("SELECT * FROM jobs WHERE id=?", (ev["job_id"],)).fetchone()
            if ev["rule_score"] < cfg.ai.min_rule_score:
                conn.execute("UPDATE evaluations SET ai_status='skipped_low' WHERE id=?", (ev["id"],))
                stats["skipped_low"] += 1
                continue
            if job["thin_data"] and not cfg.ai.grade_thin_jobs:
                conn.execute("UPDATE evaluations SET ai_status='skipped_thin' WHERE id=?", (ev["id"],))
                stats["skipped_thin"] += 1
                continue
            if calls_today(conn, cfg) >= cfg.ai.daily_cap_calls:
                stats["capped"] = True
                kv_set(conn, "ai:capped_on", datetime.now(cfg.tz).strftime("%Y-%m-%d"))
                break
            if stats["graded"] + stats["failed"] >= cfg.ai.max_calls_per_run:
                break
            try:
                grade = grade_one(conn, cfg, client, ev["id"], job, ev["profile_key"], ev["track"])
            except GraderConfigError as exc:
                # stop the whole run; the job stays pending and is graded once the setting is fixed
                stats["config_error"] = str(exc)
                kv_set(conn, "ai:config_error", {"at": utcnow(), "error": str(exc)})
                conn.commit()
                break
            if grade is None:
                if calls_today(conn, cfg) >= cfg.ai.daily_cap_calls:
                    stats["capped"] = True
                    kv_set(conn, "ai:capped_on", datetime.now(cfg.tz).strftime("%Y-%m-%d"))
                    break
                conn.execute("UPDATE evaluations SET ai_status='failed' WHERE id=?", (ev["id"],))
                stats["failed"] += 1
            else:
                apply_grade(conn, cfg, ev, job, grade)
                stats["graded"] += 1
                conn.execute("DELETE FROM kv WHERE key='ai:config_error'")
            conn.commit()
    finally:
        if own:
            client.close()
    return stats
