"""Indeed job-alert emails. STATUS: tested with a real alert email.

The text/plain part is clean and stable, so it is the primary source:

    Title
    Company - Location
    [Rp. 8.000.000 - Rp. 12.000.000 a month]
    [Easily apply]
    Snippet...
    6 days ago
    https://id.indeed.com/rc/clk/dl?jk=<job key>&...

The job key (jk) is the stable id. Nothing is fetched from Indeed.
"""
from __future__ import annotations

import re
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import urlparse

from ..models import ParseResult, RawJob
from ..textutil import detect_work_mode, parse_salary
from .base import age_to_date, clean, soup_of

KEY = "indeed"
LABEL = "Indeed job alerts"
STATUS = "tested with a real alert email"

JK = re.compile(r"[?&]jk=([0-9a-f]{8,})", re.I)
AGE = re.compile(r"^(just posted|today|active .*|\d+\+?\s*(day|hour|week|month)s?\s*ago|baru saja.*|\d+\+?\s*(hari|jam)\b.*)$", re.I)
FLAGS = re.compile(r"^(easily apply|lamar dengan mudah|urgently hiring|responsive employer|new)$", re.I)


def matches(sender: str, subject: str, msg: EmailMessage) -> bool:
    return sender.endswith("indeed.com")


def _job_from_block(block: list[str], received: datetime) -> RawJob | None:
    url = block[-1]
    m = JK.search(url)
    body = block[:-1]
    if not m or len(body) < 2:
        return None
    title = clean(body[0])
    company, location = clean(body[1]), ""
    if " - " in body[1]:
        company, location = [clean(p) for p in body[1].rsplit(" - ", 1)]
    salary_text, posted, snippet = "", None, []
    for line in body[2:]:
        line = clean(line)
        if FLAGS.match(line):
            continue
        if AGE.match(line):
            posted = age_to_date(line, received)
            continue
        if not salary_text and len(line) < 80 and parse_salary(line):
            salary_text = line
            continue
        snippet.append(line)
    host = urlparse(url).netloc or "www.indeed.com"
    text_blob = " ".join(snippet)
    mode = detect_work_mode(location, title)
    if mode != "hybrid" and re.search(r"hybrid", text_blob, re.I):
        mode = "hybrid"
    if location.lower() == "remote":
        mode, location = (mode if mode == "hybrid" else "remote"), ""
    return RawJob(
        external_id=m.group(1).lower(), title=title, company=company, location=location,
        url=f"https://{host}/viewjob?jk={m.group(1).lower()}", description=text_blob,
        salary_text=salary_text, posted_at=posted, work_mode=mode or ("onsite" if location else "remote"),
    )


def parse(msg: EmailMessage, text: str, html: str, received: datetime, subject: str = "") -> ParseResult:
    link_ids = set(JK.findall(text or "")) | set(JK.findall(html or ""))
    jobs: list[RawJob] = []
    seen: set[str] = set()
    block: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            if block and not JK.search(block[-1]):
                block = []          # header / footer paragraph, not a job
            continue
        block.append(line)
        if JK.search(line) and line.startswith("http"):
            job = _job_from_block(block, received)
            if job and job.external_id not in seen:
                seen.add(job.external_id)
                jobs.append(job)
            block = []
    if not jobs and html:
        # Fallback: anchors only (title + key). Better than nothing if the text part disappears.
        for a in soup_of(html).find_all("a", href=True):
            m = JK.search(a["href"])
            title = clean(a.get_text(" "))
            if m and title and m.group(1).lower() not in seen and len(title) > 5:
                seen.add(m.group(1).lower())
                host = urlparse(a["href"]).netloc or "www.indeed.com"
                jobs.append(RawJob(external_id=m.group(1).lower(), title=title,
                                   url=f"https://{host}/viewjob?jk={m.group(1).lower()}"))
    return ParseResult(parser=KEY, jobs=jobs, is_alert=True, link_count=len(link_ids))
