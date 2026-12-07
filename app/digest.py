"""Daily Telegram digest (one private chat per profile) and health alerts."""
from __future__ import annotations

import html
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from . import telegram
from .config import Config
from .db import kv_get, kv_set, to_ts, utcnow

ACTIVE_STAGES = ("saved", "applied", "screening", "interview")


def _esc(value: Optional[str]) -> str:
    return html.escape(value or "", quote=False)


def collect_items(conn: sqlite3.Connection, cfg: Config, profile_key: str) -> dict:
    cutoff = to_ts(datetime.now(timezone.utc) - timedelta(days=cfg.digest.max_age_days))
    out: dict = {"career": [], "side": [], "followups": []}
    profile = cfg.profiles[profile_key]
    for track_key, track in profile.tracks.items():
        limit = cfg.digest.career_top if track.kind == "career" else cfg.digest.side_top
        rows = conn.execute(
            """SELECT e.id, e.final_score, e.reason, e.role_family, e.inbox, j.title, j.company, j.city, j.country, j.url
               FROM evaluations e JOIN jobs j ON j.id=e.job_id
               WHERE e.profile_key=? AND e.track=? AND e.status='pass' AND e.hidden=0 AND e.user_hidden=0
                 AND e.digested_at IS NULL AND e.final_score>=? AND j.first_seen_at>=?
               ORDER BY e.final_score DESC, j.first_seen_at DESC LIMIT ?""",
            (profile_key, track_key, cfg.digest.min_score, cutoff, limit)).fetchall()
        out[track.kind].extend(rows)
    today = datetime.now(cfg.tz).strftime("%Y-%m-%d")
    marks = ",".join("?" * len(ACTIVE_STAGES))
    out["followups"] = conn.execute(
        f"""SELECT id, title, company, stage, follow_up_date FROM applications
            WHERE profile_key=? AND follow_up_date IS NOT NULL AND follow_up_date<>'' AND follow_up_date<=?
              AND stage IN ({marks}) ORDER BY follow_up_date""",
        (profile_key, today, *ACTIVE_STAGES)).fetchall()
    return out


def render(cfg: Config, profile_key: str, items: dict) -> str:
    """Build the HTML message. Discreet modes keep titles/companies out of the notification preview."""
    profile = cfg.profiles[profile_key]
    n_jobs = len(items["career"]) + len(items["side"])
    n_fu = len(items["followups"])
    summary = f"Your daily update: {n_jobs} new match{'es' if n_jobs != 1 else ''}"
    if n_fu:
        summary += f", {n_fu} follow-up{'s' if n_fu != 1 else ''} due"
    summary += "."
    if profile.discreet == "summary_only":
        return f"{summary}\n<a href=\"{cfg.app.base_url}\">Open Job Radar</a>"

    spoil = profile.discreet == "spoiler"

    def hide(text: str) -> str:
        return f"<tg-spoiler>{text}</tg-spoiler>" if spoil else text

    lines = [summary if spoil else f"<b>Job Radar - {datetime.now(cfg.tz).strftime('%a %d %b')}</b>"]

    def section(title: str, rows: list) -> None:
        if not rows:
            return
        lines.append("")
        lines.append(f"<b>{title}</b>")
        for i, r in enumerate(rows, 1):
            place = r["city"] or r["country"] or ("Remote" if r["inbox"] == "remote" else "On-site")
            label = f"{_esc(r['title'])} - {_esc(r['company'] or 'company not stated')} - {_esc(place)}"
            link = f"<a href=\"{html.escape(r['url'] or cfg.app.base_url)}\">open</a>"
            lines.append(f"{i}. {hide(label)} | <b>{r['final_score']}</b> | {link}")
            reason = r["reason"] or (f"Rule match: {r['role_family']}" if r["role_family"] else "")
            if reason:
                lines.append(f"   {hide(_esc(reason))}")

    section("Career", items["career"])
    section("Side income", items["side"])
    if items["followups"]:
        lines.append("")
        lines.append("<b>Follow-ups due</b>")
        for f in items["followups"]:
            label = f"{_esc(f['title'])} - {_esc(f['company'] or '')} ({f['stage']})"
            lines.append(f"- {hide(label)} | due {f['follow_up_date']}")
    lines.append("")
    lines.append(f"<a href=\"{cfg.app.base_url}\">Open Job Radar</a>")
    return "\n".join(lines)


def _sent_recently(conn: sqlite3.Connection, profile_key: str, kinds: tuple[str, ...], hours: float) -> bool:
    cutoff = to_ts(datetime.now(timezone.utc) - timedelta(hours=hours))
    marks = ",".join("?" * len(kinds))
    return conn.execute(
        f"SELECT 1 FROM digests WHERE profile_key=? AND ok=1 AND kind IN ({marks}) AND sent_at>=? LIMIT 1",
        (profile_key, *kinds, cutoff)).fetchone() is not None


def send_digests(conn: sqlite3.Connection, cfg: Config, force: bool = False,
                 client: Optional[httpx.Client] = None) -> dict:
    """Send each profile its digest. Nothing new -> silent, except one short note a week."""
    results: dict = {}
    for profile_key, profile in cfg.profiles.items():
        chat = telegram.chat_id_for(profile.telegram_chat_env)
        if not chat:
            results[profile_key] = "skipped: chat id not set"
            continue
        if not force and _sent_recently(conn, profile_key, ("daily",), 12):
            results[profile_key] = "skipped: already sent today"
            continue
        items = collect_items(conn, cfg, profile_key)
        n_jobs = len(items["career"]) + len(items["side"])
        silent = profile.discreet != "off"
        if n_jobs == 0 and not items["followups"]:
            is_note_day = datetime.now(cfg.tz).weekday() == cfg.schedule.weekly_note_weekday
            if (is_note_day or force) and not _sent_recently(conn, profile_key, ("daily", "weekly_nothing"), 24 * 6):
                ok, err = telegram.send(chat, "Job Radar: nothing new this week.", silent=silent, client=client)
                conn.execute("INSERT INTO digests(profile_key,sent_at,kind,item_count,ok,error) VALUES(?,?,?,?,?,?)",
                             (profile_key, utcnow(), "weekly_nothing", 0, 1 if ok else 0, err or None))
                results[profile_key] = "weekly nothing-new note sent" if ok else f"error: {err}"
            else:
                results[profile_key] = "nothing new: no message"
            continue
        ok, err = telegram.send(chat, render(cfg, profile_key, items), silent=silent, client=client)
        conn.execute("INSERT INTO digests(profile_key,sent_at,kind,item_count,ok,error) VALUES(?,?,?,?,?,?)",
                     (profile_key, utcnow(), "daily", n_jobs, 1 if ok else 0, err or None))
        if ok:
            ids = [r["id"] for r in items["career"] + items["side"]]
            conn.executemany("UPDATE evaluations SET digested_at=? WHERE id=?", [(utcnow(), i) for i in ids])
        results[profile_key] = f"sent {n_jobs} jobs, {len(items['followups'])} follow-ups" if ok else f"error: {err}"
    return results


def send_alerts(conn: sqlite3.Connection, cfg: Config, client: Optional[httpx.Client] = None) -> list[str]:
    """Tell the operator (digest.alerts_profile) when a source breaks, the AI cap is hit or the AI setup is wrong.

    Once per incident. An incident is only marked as reported after Telegram accepted the message, so an
    alert raised while Telegram is not configured or unreachable is sent on a later run instead of being lost.
    """
    profile = cfg.profiles.get(cfg.digest.alerts_profile)
    if not profile:
        return []
    messages: list[str] = []
    marks: dict[str, object] = {}
    rows = conn.execute(
        """SELECT key, label, health, last_error, consecutive_failures FROM sources
           WHERE (health='error' AND consecutive_failures>=2) OR health='parser_zero'""").fetchall()
    for r in rows:
        signature = f"{r['health']}:{(r['last_error'] or '')[:80]}"
        if kv_get(conn, f"alerted:{r['key']}") == signature:
            continue
        marks[f"alerted:{r['key']}"] = signature
        if r["health"] == "parser_zero":
            messages.append(f"Parser problem: <b>{_esc(r['label'] or r['key'])}</b> extracted no jobs from an alert "
                            f"email that contains job links. The email layout probably changed.")
        else:
            messages.append(f"Source failing: <b>{_esc(r['label'] or r['key'])}</b> "
                            f"({r['consecutive_failures']} runs): {_esc((r['last_error'] or '')[:150])}")
    healthy = conn.execute("SELECT key FROM sources WHERE health IN ('ok','empty')").fetchall()
    for r in healthy:
        conn.execute("DELETE FROM kv WHERE key=?", (f"alerted:{r['key']}",))
    today = datetime.now(cfg.tz).strftime("%Y-%m-%d")
    if kv_get(conn, "ai:capped_on") == today and kv_get(conn, "alerted:ai_cap") != today:
        marks["alerted:ai_cap"] = today
        messages.append(f"AI grading stopped: daily cap of {cfg.ai.daily_cap_calls} calls reached. "
                        f"Remaining jobs keep their rule score and are graded tomorrow.")
    ai_error = kv_get(conn, "ai:config_error")
    if ai_error and kv_get(conn, "alerted:ai_config") != ai_error.get("error"):
        marks["alerted:ai_config"] = ai_error.get("error")
        messages.append(f"AI grading stopped: {_esc(ai_error.get('error'))}. Jobs stay queued until it is fixed.")
    elif not ai_error:
        conn.execute("DELETE FROM kv WHERE key='alerted:ai_config'")
    if messages:
        chat = telegram.chat_id_for(profile.telegram_chat_env)
        ok, err = telegram.send(chat, "<b>Job Radar alert</b>\n" + "\n".join(f"- {m}" for m in messages), client=client)
        conn.execute("INSERT INTO digests(profile_key,sent_at,kind,item_count,ok,error) VALUES(?,?,?,?,?,?)",
                     (cfg.digest.alerts_profile, utcnow(), "alert", len(messages), 1 if ok else 0, err or None))
        if ok:
            for key, value in marks.items():
                kv_set(conn, key, value)
    return messages
