"""Reads job-alert emails over IMAP (read-only) and feeds them to the parsers."""
from __future__ import annotations

import imaplib
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .config import Config
from .db import kv_get, kv_set, to_ts, utcnow
from .emailparsers import parse_email, parser_catalog
from .ingest import record_run, store_jobs

PREFIX_RE = r"(?:^|[\s\"'“”(\[:])({keys})\s*[–—-]\s"


def profile_from_prefix(cfg: Config, *texts: str) -> Optional[str]:
    """Alert names start with 'W – ' or 'V – ' (config email.subject_prefixes)."""
    if not cfg.email.subject_prefixes:
        return None
    keys = "|".join(re.escape(k) for k in cfg.email.subject_prefixes)
    pattern = re.compile(PREFIX_RE.format(keys=keys))
    for text in texts:
        m = pattern.search(text or "")
        if m:
            return cfg.email.subject_prefixes.get(m.group(1))
    return None


def profile_from_labels(cfg: Config, labels: list[str]) -> Optional[str]:
    by_name = {f.name.lower(): f.profile for f in cfg.email.folders if f.profile}
    for label in labels:
        if label.lower() in by_name:
            return by_name[label.lower()]
    return None


def ensure_parser_sources(conn: sqlite3.Connection) -> None:
    for key, label, status in parser_catalog():
        conn.execute("INSERT OR IGNORE INTO sources(key,kind,label,note) VALUES(?,?,?,?)", (key, "email", label, status))
        conn.execute("UPDATE sources SET label=?, note=? WHERE key=?", (label, status, key))


def process_raw(conn: sqlite3.Connection, cfg: Config, raw: bytes, folder: str = "manual", uid: int = 0,
                folder_profile: Optional[str] = None, labels: Optional[list[str]] = None) -> dict:
    """Parse one raw email and store its jobs. Safe to call twice (Message-ID de-dupes)."""
    started = utcnow()
    meta, result = parse_email(raw)
    message_id = meta.message_id or f"<no-id-{folder}-{uid}-{len(raw)}>"
    if conn.execute("SELECT 1 FROM emails WHERE message_id=?", (message_id,)).fetchone():
        return {"duplicate": True, "jobs": 0, "new": 0, "parser": result.parser}

    profile = folder_profile or profile_from_labels(cfg, labels or []) or \
        profile_from_prefix(cfg, meta.subject, raw[:20000].decode("utf-8", "replace"))
    zero = result.is_alert and not result.jobs and result.link_count >= 3
    health_flag = "parser_zero" if (zero or result.fallback_used) else None

    raw_path = None
    if cfg.email.keep_raw_days > 0:
        raw_dir = cfg.data_path / "raw_emails"
        raw_dir.mkdir(parents=True, exist_ok=True)
        fname = re.sub(r"[^a-zA-Z0-9]+", "_", message_id)[:80] + ".eml"
        (raw_dir / fname).write_bytes(raw)
        raw_path = str(raw_dir / fname)

    cur = conn.execute(
        """INSERT INTO emails(message_id,folder,imap_uid,profile_key,sender,subject,received_at,parser,is_alert,
               link_count,jobs_extracted,health_flag,raw_path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (message_id, folder, uid, profile, meta.sender, meta.subject[:300], to_ts(meta.received), result.parser,
         1 if result.is_alert else 0, result.link_count, len(result.jobs), health_flag, raw_path, started))
    email_id = cur.lastrowid
    fetched = new = 0
    if result.is_alert:
        for job in result.jobs:
            job.hint_profile = profile
            if job.posted_at is None:
                job.posted_at = meta.received
        if result.parser.startswith("generic:"):
            sighting_key, source_key = "email:" + result.parser.split(":", 1)[1], "email:generic"
        else:
            sighting_key = source_key = f"email:{result.parser}"
        fetched, new = store_jobs(conn, cfg, sighting_key, result.jobs, email_id=email_id)
        label = dict((k, l) for k, l, _ in parser_catalog()).get(source_key, source_key)
        record_run(conn, source_key, "email", label, started, fetched, new,
                   None, health="parser_zero" if health_flag else None)
    return {"duplicate": False, "jobs": fetched, "new": new, "parser": result.parser, "profile": profile,
            "health_flag": health_flag, "is_alert": result.is_alert}


def _parse_labels(fetch_head: bytes) -> list[str]:
    m = re.search(rb"X-GM-LABELS \((.*?)\)", fetch_head)
    if not m:
        return []
    return [p.strip('"\\') for p in re.findall(r'"[^"]*"|\S+', m.group(1).decode("utf-8", "replace"))]


def fetch_and_process(conn: sqlite3.Connection, cfg: Config) -> dict:
    """Connect to IMAP, read new mail from each configured folder, never mark anything read."""
    stats = {"emails": 0, "jobs": 0, "new": 0, "flags": 0, "errors": []}
    if not cfg.email.enabled:
        return stats
    ensure_parser_sources(conn)
    user = os.environ.get(cfg.email.user_env, "")
    password = os.environ.get(cfg.email.password_env, "").replace(" ", "")
    started = utcnow()
    if not user or not password:
        record_run(conn, "email:imap", "email", "IMAP mailbox", started, 0, 0,
                   f"{cfg.email.user_env} / {cfg.email.password_env} not set in .env")
        stats["errors"].append("missing IMAP credentials")
        return stats
    is_gmail = "gmail" in cfg.email.host.lower()
    try:
        box = imaplib.IMAP4_SSL(cfg.email.host, cfg.email.port)
        box.login(user, password)
    except Exception as exc:  # noqa: BLE001
        record_run(conn, "email:imap", "email", "IMAP mailbox", started, 0, 0, f"login failed: {exc}")
        stats["errors"].append(f"login failed: {exc}")
        return stats
    try:
        for folder in cfg.email.folders:
            try:
                typ, _ = box.select(f'"{folder.name}"', readonly=True)
                if typ != "OK":
                    raise RuntimeError(f"cannot open folder/label '{folder.name}'")
                validity = (box.response("UIDVALIDITY")[1] or [b"0"])[0]
                validity = validity.decode() if isinstance(validity, bytes) else str(validity)
                state_key = f"imap:{folder.name}:{validity}"
                last_uid = int(kv_get(conn, state_key, 0) or 0)
                if last_uid:
                    typ, data = box.uid("SEARCH", None, f"UID {last_uid + 1}:*")
                else:
                    since = (datetime.now(timezone.utc) - timedelta(days=cfg.email.initial_lookback_days)).strftime("%d-%b-%Y")
                    typ, data = box.uid("SEARCH", None, f"SINCE {since}")
                uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > last_uid)
                for uid in uids[: cfg.email.max_messages_per_run]:
                    items = "(BODY.PEEK[] X-GM-LABELS)" if is_gmail else "(BODY.PEEK[])"
                    typ, msg_data = box.uid("FETCH", str(uid), items)
                    raw, head = b"", b""
                    for part in msg_data or []:
                        if isinstance(part, tuple):
                            head, raw = part[0], part[1]
                        elif isinstance(part, bytes):
                            head += part
                    if raw:
                        out = process_raw(conn, cfg, raw, folder.name, uid, folder.profile, _parse_labels(head))
                        if not out.get("duplicate"):
                            stats["emails"] += 1
                            stats["jobs"] += out["jobs"]
                            stats["new"] += out["new"]
                            stats["flags"] += 1 if out.get("health_flag") else 0
                    kv_set(conn, state_key, uid)
                    conn.commit()
            except Exception as exc:  # noqa: BLE001 - one bad folder must not stop the rest
                stats["errors"].append(f"{folder.name}: {exc}")
        record_run(conn, "email:imap", "email", "IMAP mailbox", started, stats["emails"], stats["new"],
                   "; ".join(stats["errors"]) or None)
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    return stats


def cleanup_raw(cfg: Config) -> int:
    """Delete stored raw emails older than email.keep_raw_days."""
    raw_dir = cfg.data_path / "raw_emails"
    if not raw_dir.exists():
        return 0
    cutoff = datetime.now().timestamp() - cfg.email.keep_raw_days * 86400
    removed = 0
    for f in Path(raw_dir).glob("*.eml"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed
