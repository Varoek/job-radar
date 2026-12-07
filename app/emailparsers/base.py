"""Shared helpers for alert-email parsers."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Optional

from bs4 import BeautifulSoup

FORWARD_MARKERS = ("forwarded message", "pesan yang diteruskan", "pesan terusan", "original message")


def bodies(msg: EmailMessage) -> tuple[str, str]:
    """-> (text/plain, text/html) decoded to str ('' when missing)."""
    text, html = "", ""
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001 - broken charset etc.
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", "replace")
        if not isinstance(content, str):
            continue
        if ctype == "text/plain" and not text:
            text = content
        elif ctype == "text/html" and not html:
            html = content
    return text, html


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "html.parser")


def received_at(msg: EmailMessage) -> datetime:
    try:
        dt = parsedate_to_datetime(msg.get("Date", ""))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        return datetime.now(timezone.utc)


def unwrap_forward(msg: EmailMessage, text: str, html: str) -> tuple[str, str, bool]:
    """Find the original sender and subject of a (possibly forwarded) alert.

    * Gmail *filter* forwarding keeps the original From header, so nothing to do.
    * A *manual* forward has the user's address in From and a quoted header
      block ("---------- Forwarded message ---------  From: X <x@y>") in the body.
    """
    sender = parseaddr(msg.get("From", ""))[1].lower()
    subject = re.sub(r"^\s*((fwd?|fw|trs|terusan)\s*:\s*)+", "", str(msg.get("Subject", "")), flags=re.I).strip()
    blob = text or BeautifulSoup(html or "", "html.parser").get_text("\n")
    head = blob[:6000]
    low = head.lower()
    if any(marker in low for marker in FORWARD_MARKERS):
        m = re.search(r"^\s*(?:from|dari)\s*:\s*.*?<?([\w.+-]+@[\w.-]+\.\w+)>?\s*$", head, flags=re.I | re.M)
        s = re.search(r"^\s*(?:subject|subjek|perihal)\s*:\s*(.+)$", head, flags=re.I | re.M)
        if m:
            return m.group(1).lower(), (s.group(1).strip() if s else subject), True
    return sender, subject, False


def stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(p.strip().lower() for p in parts).encode("utf-8")).hexdigest()[:20]


_AGE = [
    (r"just posted|today|baru saja|hari ini|baru diposting|just now|new\b", 0),
    (r"yesterday|kemarin", 1),
]


def age_to_date(text: str, ref: datetime) -> Optional[datetime]:
    """'3 days ago' / 'Just posted' / '2 hari yang lalu' -> datetime."""
    t = (text or "").strip().lower()
    if not t:
        return None
    m = re.search(r"(\d+)\+?\s*(hour|jam|day|hari|week|minggu|month|bulan)", t)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        days = {"hour": 0, "jam": 0, "day": n, "hari": n, "week": 7 * n, "minggu": 7 * n,
                "month": 30 * n, "bulan": 30 * n}[unit]
        return ref - timedelta(days=days)
    m = re.search(r"\b(\d+)\s*([hdwm])\b(?:\s*(?:ago|lalu))?", t)   # SEEK short form: "2d ago", "5h ago"
    if m:
        n = int(m.group(1))
        return ref - timedelta(days={"h": 0, "d": n, "w": 7 * n, "m": 30 * n}[m.group(2)])
    for pattern, days in _AGE:
        if re.search(pattern, t):
            return ref - timedelta(days=days)
    return None


def clean(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()
