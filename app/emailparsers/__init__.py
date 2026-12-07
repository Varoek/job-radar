"""Alert-email parser registry and dispatch.

One module per sender. Each exposes KEY, LABEL, STATUS, matches() and parse().
To add a sender: copy indeed.py, register it in PARSERS below (before
`generic`), and add a fixture .eml plus a test under tests/.
"""
from __future__ import annotations

import email
from dataclasses import dataclass
from datetime import datetime
from email import policy
from email.message import EmailMessage

from ..models import ParseResult
from . import generic, indeed, linkedin
from .base import bodies, received_at, unwrap_forward
from .seekfamily import jobstreet, seek

PARSERS = [linkedin, jobstreet, seek, indeed]     # generic is the fallback, always last


@dataclass
class EmailMeta:
    message_id: str
    sender: str
    subject: str
    received: datetime
    forwarded: bool


def parser_catalog() -> list[tuple[str, str, str]]:
    """-> [(source key, label, status note)] for the Sources page."""
    rows = [(f"email:{p.KEY}", p.LABEL, p.STATUS) for p in PARSERS]
    rows.append(("email:generic", generic.LABEL, generic.STATUS))
    return rows


def parse_email(raw: bytes) -> tuple[EmailMeta, ParseResult]:
    msg: EmailMessage = email.message_from_bytes(raw, policy=policy.default)  # type: ignore[assignment]
    text, html = bodies(msg)
    sender, subject, forwarded = unwrap_forward(msg, text, html)
    received = received_at(msg)
    meta = EmailMeta(message_id=str(msg.get("Message-ID", "")).strip(), sender=sender, subject=subject,
                     received=received, forwarded=forwarded)
    for parser in PARSERS:
        if parser.matches(sender, subject, msg):
            result = parser.parse(msg, text, html, received, subject)
            if result.is_alert and not result.jobs:
                # Dedicated parser found nothing: try the generic one, but keep the
                # dedicated parser's name so the health flag points at the right module.
                fallback = generic.parse(msg, text, html, received, subject, sender)
                if fallback.jobs:
                    result.jobs = fallback.jobs
                    result.link_count = max(result.link_count, fallback.link_count)
                    result.fallback_used = True
                    result.note = "dedicated parser found 0 jobs; generic fallback used"
            return meta, result
    return meta, generic.parse(msg, text, html, received, subject, sender)
