"""Generic fallback parser: pulls job-looking links (title + URL) from any alert.

Used for senders without a dedicated parser (Glints, Kalibrr, MyCareersFuture,
newsletters...) and as a safety net when a dedicated parser extracts nothing.
It only knows the title and the link, so jobs it produces are "thin".
"""
from __future__ import annotations

import re
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import urlparse

from ..models import ParseResult, RawJob
from .base import clean, soup_of, stable_id

KEY = "generic"
LABEL = "Generic alert parser (title + link)"
STATUS = "fallback - extracts titles and links only"

SKIP_HREF = re.compile(
    r"(unsubscribe|berhenti|preferences|privacy|privasi|/terms|(?:/|\.)(?:help|support|settings)(?:/|\?|\.|$)|mailto:|facebook\.com|"
    r"twitter\.com|x\.com/|instagram\.com|youtube\.com|play\.google|apps\.apple|itunes\.apple|/legal|"
    r"list-manage|linkedin\.com/(comm/)?(company|help|feed|psettings|mypreferences|search)|tiktok\.com)", re.I)
SKIP_TEXT = re.compile(
    r"^(view|see|lihat|show|browse|apply|lamar|open|read|click|manage|edit|update|learn|download|unduh|get|"
    r"follow|ya|tidak|yes|no|here|more|home|login|log in|sign in|masuk|contact|hubungi|about|jobs?)\b", re.I)
JOB_HREF = re.compile(r"(job|career|karir|lowongan|vacanc|position|opening|viewjob|apply|/role)", re.I)

SENDER_KEYS = {
    "glints.com": "glints", "kalibrr.com": "kalibrr", "mycareersfuture.gov.sg": "mycareersfuture",
    "wsg.gov.sg": "mycareersfuture", "nodesk.co": "nodesk", "substack.com": "newsletter", "proz.com": "proz",
}


def sender_key(sender: str) -> str:
    domain = sender.split("@")[-1].lower()
    for suffix, key in SENDER_KEYS.items():
        if domain.endswith(suffix):
            return key
    return "other"


def matches(sender: str, subject: str, msg: EmailMessage) -> bool:
    return True


def parse(msg: EmailMessage, text: str, html: str, received: datetime, subject: str = "",
          sender: str = "") -> ParseResult:
    jobs: list[RawJob] = []
    seen: set[str] = set()
    for a in soup_of(html).find_all("a", href=True):
        href = a["href"].strip()
        if not href.startswith("http") or SKIP_HREF.search(href):
            continue
        title = clean(a.get_text(" "))
        if not (8 <= len(title) <= 140) or len(title.split()) < 2 or SKIP_TEXT.match(title):
            continue
        if not JOB_HREF.search(href) and not JOB_HREF.search(urlparse(href).netloc):
            # Tracking redirects hide the path; accept them only when the text looks like a role.
            if not re.search(r"(manager|engineer|officer|specialist|analyst|lead|head|staff|writer|editor|"
                             r"designer|consultant|admin|support|supervisor|coordinator|executive|developer|"
                             r"translator|procurement|supply chain)", title, re.I):
                continue
        ext = stable_id(title, sender.split("@")[-1])
        if ext in seen:
            continue
        seen.add(ext)
        jobs.append(RawJob(external_id=ext, title=title, url=href))
        if len(jobs) >= 40:
            break
    return ParseResult(parser=f"generic:{sender_key(sender)}", jobs=jobs, is_alert=True, link_count=len(jobs))
