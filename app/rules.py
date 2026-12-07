"""Cheap rule filter and rule-based score. Runs before any AI call.

For every job we look at each profile/track and answer:
  * is it plausible at all (a target-role keyword matches)?  no -> no row
  * should it be dropped (stale, wrong place, blocked, not remote-eligible)?
  * does it belong to a company group page (e.g. Employer)?
  * otherwise: pass, with a 0-100 rule score.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Optional

from .companymatch import find_group
from .config import Config, Track
from .db import jdump, parse_ts, utcnow
from .textutil import contains_phrase, monthly, norm, remote_eligibility


def _match_family(track: Track, title_n: str, desc_n: str) -> Optional[tuple[int, str, str, str]]:
    """-> (index, family name, priority, where) for the best keyword hit."""
    for where, hay in (("title", title_n), ("description", desc_n)):
        for idx, fam in enumerate(track.role_families):
            for kw in fam.keywords:
                if contains_phrase(hay, kw):
                    return idx, fam.name, fam.priority, where
    return None


def salary_check(cfg: Config, job: sqlite3.Row, track: Track, inbox: str) -> tuple[int, Optional[float]]:
    """-> (below_minimum 0/1, gap_pct). Missing salary never counts against a job."""
    if job["salary_max"] is None and job["salary_min"] is None:
        return 0, None
    offered = monthly(job["salary_max"] or job["salary_min"], job["period"])
    currency = job["currency"]
    if offered is None or not currency:
        return 0, None
    if inbox == "remote":
        minimum, min_cur = track.salary_min.get("remote"), "USD"
    else:
        market = cfg.markets.get(job["market"] or "")
        minimum = track.salary_min.get(job["market"] or "")
        min_cur = market.currency if market else None
    if not minimum or not min_cur:
        return 0, None
    offered_conv = offered if currency == min_cur else cfg.convert(offered, currency, min_cur)
    if offered_conv is None:
        return 0, None
    if offered_conv >= minimum:
        return 0, 0.0
    return 1, round((minimum - offered_conv) / minimum * 100, 1)


def evaluate(cfg: Config, job: sqlite3.Row, profile_key: str, track_key: str,
             not_member: set[tuple[str, str]], now: Optional[datetime] = None) -> Optional[dict]:
    """Evaluate one job for one profile/track. None = not plausible, store nothing."""
    track = cfg.profiles[profile_key].tracks[track_key]
    now = now or datetime.now(timezone.utc)
    title_n = norm(job["title"])
    desc_n = norm((job["description"] or "") + " " + (job["tags"] or ""))
    hit = _match_family(track, title_n, desc_n)
    if not hit:
        return None
    idx, family, priority, where = hit
    inbox = "remote" if job["work_mode"] == "remote" else "onsite"
    reasons: list[str] = [f"matched '{family}' in {where}"]
    res = {
        "inbox": inbox, "status": "pass", "role_family": family, "rule_score": 0, "reasons": reasons,
        "remote_eligible": None, "below_minimum": 0, "gap_pct": None, "hidden": 0, "hidden_reason": None,
        "group_key": None, "group_match": None,
    }

    def drop(reason: str) -> dict:
        res["status"] = "drop"
        reasons.append(reason)
        return res

    if inbox not in track.modes:
        return drop(f"{inbox} jobs are not part of this track")
    for kw in track.blocked_keywords:
        if contains_phrase(title_n, kw):
            return drop(f"blocked keyword '{kw}'")

    posted = parse_ts(job["posted_at"]) or parse_ts(job["first_seen_at"]) or now
    age_days = (now - posted).total_seconds() / 86400
    limit = cfg.rules.freshness_days_remote if inbox == "remote" else cfg.rules.freshness_days_onsite
    if age_days > limit:
        return drop(f"stale: {age_days:.0f} days old (limit {limit})")

    market_bonus = 0
    if inbox == "onsite":
        market = cfg.markets.get(job["market"] or "")
        if not market or job["market"] not in track.markets:
            return drop(f"location '{job['location_raw']}' is outside this track's markets")
        if not market.enabled:
            return drop(f"market '{job['market']}' is disabled")
        if not job["city"]:
            return drop(f"location '{job['location_raw']}' is not one of the target cities")
        market_bonus = {1: 5, 2: 3}.get(market.priority, 1)
    else:
        elig, why = remote_eligibility(job["remote_region"], (job["title"] or "") + "\n" + (job["description"] or ""),
                                       cfg.rules.remote_allowed_regions, cfg.rules.remote_block_patterns)
        res["remote_eligible"] = elig
        if elig == "no":
            return drop(f"not workable from Indonesia ({why})")
        reasons.append(f"remote eligibility: {elig}")

    group_key, group_match = find_group(job["company"], profile_key, cfg.company_groups, not_member)
    if group_key:
        res.update(status="group", group_key=group_key, group_match=group_match)
        reasons.append(f"company matches group '{group_key}' ({group_match})")

    below, gap = salary_check(cfg, job, track, inbox)
    res["below_minimum"], res["gap_pct"] = below, gap
    if below and gap is not None and gap > cfg.rules.below_min_hide_gap_pct:
        res["hidden"], res["hidden_reason"] = 1, f"salary {gap:.0f}% below minimum"
        reasons.append(res["hidden_reason"])

    base = {("title", "primary"): 70, ("title", "secondary"): 58,
            ("description", "primary"): 45, ("description", "secondary"): 38}[(where, priority)]
    score = base + max(0, 8 - 2 * idx) + market_bonus
    if age_days <= 2:
        score += 4
    if gap == 0.0:
        score += 5
    if below:
        score -= 10
    if res["remote_eligible"] == "yes":
        score += 3
    elif res["remote_eligible"] == "unknown":
        score -= 5
    res["rule_score"] = max(0, min(100, int(score)))
    return res


def load_not_member(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute("SELECT group_key, company_norm FROM company_overrides WHERE decision='not_member'").fetchall()
    return {(r["group_key"], r["company_norm"]) for r in rows}


def evaluate_pending(conn: sqlite3.Connection, cfg: Config, limit: int = 2000) -> dict:
    """Evaluate jobs whose evaluated_at is NULL. Keeps user state on existing rows."""
    not_member = load_not_member(conn)
    stats = {"jobs": 0, "pass": 0, "drop": 0, "group": 0}
    jobs = conn.execute("SELECT * FROM jobs WHERE evaluated_at IS NULL ORDER BY id LIMIT ?", (limit,)).fetchall()
    now_s = utcnow()
    for job in jobs:
        stats["jobs"] += 1
        hints = conn.execute("SELECT DISTINCT hint_profile FROM job_sightings WHERE job_id=?", (job["id"],)).fetchall()
        hint_set = {h["hint_profile"] for h in hints}
        profiles = list(cfg.profiles) if (None in hint_set or not hint_set) else [p for p in cfg.profiles if p in hint_set]
        for pk in profiles:
            for tk in cfg.profiles[pk].tracks:
                res = evaluate(cfg, job, pk, tk, not_member)
                existing = conn.execute("SELECT id, ai_status FROM evaluations WHERE job_id=? AND profile_key=? AND track=?",
                                        (job["id"], pk, tk)).fetchone()
                if res is None:
                    if existing:
                        conn.execute("UPDATE evaluations SET status='drop', rule_reasons=? WHERE id=?",
                                     (jdump(["no longer matches any target role"]), existing["id"]))
                    continue
                stats[res["status"]] += 1
                ai_status = "pending" if res["status"] == "pass" else "none"
                if existing:
                    keep_ai = existing["ai_status"] == "ok"
                    conn.execute(
                        """UPDATE evaluations SET inbox=?, status=?, rule_reasons=?, rule_score=?, role_family=?,
                               remote_eligible=COALESCE(?,remote_eligible), below_minimum=?, gap_pct=?, hidden=?,
                               hidden_reason=?, group_key=?, group_match=?,
                               ai_status=CASE WHEN ? THEN ai_status ELSE ? END,
                               final_score=CASE WHEN ? THEN final_score ELSE ? END
                           WHERE id=?""",
                        (res["inbox"], res["status"], jdump(res["reasons"]), res["rule_score"], res["role_family"],
                         res["remote_eligible"], res["below_minimum"], res["gap_pct"], res["hidden"],
                         res["hidden_reason"], res["group_key"], res["group_match"],
                         keep_ai, ai_status, keep_ai, res["rule_score"], existing["id"]))
                else:
                    conn.execute(
                        """INSERT INTO evaluations(job_id,profile_key,track,inbox,status,rule_reasons,rule_score,
                               role_family,ai_status,final_score,remote_eligible,below_minimum,gap_pct,hidden,
                               hidden_reason,group_key,group_match,created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (job["id"], pk, tk, res["inbox"], res["status"], jdump(res["reasons"]), res["rule_score"],
                         res["role_family"], ai_status, res["rule_score"], res["remote_eligible"],
                         res["below_minimum"], res["gap_pct"], res["hidden"], res["hidden_reason"],
                         res["group_key"], res["group_match"], now_s))
        conn.execute("UPDATE jobs SET evaluated_at=? WHERE id=?", (now_s, job["id"]))
    return stats


def reevaluate_all(conn: sqlite3.Connection, cfg: Config) -> dict:
    """After a config change: re-run the rules on everything (AI grades are kept)."""
    conn.execute("UPDATE jobs SET evaluated_at=NULL")
    total = {"jobs": 0, "pass": 0, "drop": 0, "group": 0}
    while True:
        stats = evaluate_pending(conn, cfg)
        for k in total:
            total[k] += stats[k]
        if stats["jobs"] == 0:
            break
    return total
