"""LinkedIn job-alert emails.

STATUS: tested against one real job-alert digest (template
email_job_alert_digest_01, direct delivery). The Gmail auto-forward wrapper is
still covered by a synthetic fixture only. "Career insights" mails (no job
posts) are recognised and ignored.

The plain-text part carries title / company / location; the work mode
("(Remote)", "(Hybrid)", "(On-site)") only exists in the HTML part, so both
parts are read and merged per job id.

Nothing is fetched from LinkedIn: the job id is read out of the link text and
a clean https://www.linkedin.com/jobs/view/<id>/ URL is built from it.
"""
from __future__ import annotations

import re
from datetime import datetime
from email.message import EmailMessage

from ..models import ParseResult, RawJob
from ..textutil import detect_work_mode
from .base import clean, soup_of

KEY = "linkedin"
LABEL = "LinkedIn job alerts"
STATUS = "tested with a real job-alert digest (forwarded copy: synthetic only)"

JOB_LINK = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/\s?\"']*-)?(\d{6,})", re.I)
NOISE = re.compile(
    r"^(view job|lihat pekerjaan|actively (recruiting|hiring)|easy apply|lamar mudah|apply with|"
    r"this company is actively hiring|be an early applicant|promoted|new|baru|\d+ (school|company) alum|"
    r"\d+ connections?|see all jobs|your job alert|fast growing|top applicant|\d+\+? new jobs?|"
    r"(from|date|subject|to|dari|tanggal|kepada|perihal)\s*:)",
    re.I)
SEPARATOR = re.compile(r"^[\s\-_=*·.]{5,}$")


def matches(sender: str, subject: str, msg: EmailMessage) -> bool:
    return sender.endswith("linkedin.com")


def _split_company_location(line: str) -> tuple[str, str]:
    for sep in (" · ", " • ", " | "):
        if sep in line:
            a, b = line.split(sep, 1)
            return clean(a), clean(b)
    return clean(line), ""


def _from_text(text: str) -> dict[str, dict]:
    found: dict[str, dict] = {}
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    for i, line in enumerate(lines):
        m = JOB_LINK.search(line)
        if not m or m.group(1) in found:
            continue
        block: list[str] = []
        j = i - 1
        blanks = 0
        while j >= 0 and len(block) < 6:
            cur = lines[j].strip()
            if JOB_LINK.search(cur) or SEPARATOR.match(cur):
                break
            if not cur:
                blanks += 1
                # title / company / location sit directly above the link; a blank line ends the block
                if (blanks > 1 and block) or len(block) >= 2:
                    break
            else:
                blanks = 0
                if not NOISE.match(cur) and "http" not in cur:
                    block.insert(0, clean(cur))
            j -= 1
        if not block:
            continue
        title = block[0]
        company, location = ("", "")
        if len(block) >= 2:
            company, location = _split_company_location(block[1])
        if not location and len(block) >= 3:
            location = block[2]
        found[m.group(1)] = {"title": title, "company": company, "location": location}
    return found


def _from_html(html: str) -> dict[str, dict]:
    found: dict[str, dict] = {}
    soup = soup_of(html)
    for a in soup.find_all("a", href=True):
        m = JOB_LINK.search(a["href"])
        if not m:
            continue
        title = clean(a.get_text(" "))
        if not title or NOISE.match(title) or m.group(1) in found:
            continue
        company, location = "", ""
        container = a.find_parent(["td", "div"])
        hops = 0
        while container is not None and hops < 4:
            strings = [clean(s) for s in container.stripped_strings]
            strings = [s for s in strings if s and s != title and not NOISE.match(s)]
            if strings:
                company, location = _split_company_location(strings[0])
                if not location and len(strings) > 1:
                    location = strings[1]
                break
            container = container.find_parent(["td", "div", "table"])
            hops += 1
        found[m.group(1)] = {"title": title, "company": company, "location": location}
    return found


def parse(msg: EmailMessage, text: str, html: str, received: datetime, subject: str = "") -> ParseResult:
    template = str(msg.get("X-LinkedIn-Template", "")).lower()
    link_ids = set(JOB_LINK.findall(html or "")) | set(JOB_LINK.findall(text or ""))
    looks_like_alert = ("job_alert" in template or "jobalert" in str(msg.get("From", "")).lower()
                        or "job alert" in (subject or "").lower())
    if not link_ids and not looks_like_alert:
        return ParseResult(parser=KEY, is_alert=False, note=f"not a job alert (template '{template or 'unknown'}')")

    by_text, by_html = _from_text(text), _from_html(html)
    jobs: list[RawJob] = []
    for job_id in sorted(set(by_text) | set(by_html)):
        t, h = by_text.get(job_id, {}), by_html.get(job_id, {})
        title = t.get("title") or h.get("title") or ""
        company = t.get("company") or h.get("company") or ""
        location = t.get("location") or h.get("location") or ""
        if not title:
            continue
        mode = detect_work_mode(h.get("location") or "") or detect_work_mode(location)
        location = clean(re.sub(r"\((remote|hybrid|on-?site|jarak jauh|hibrida|di lokasi)\)", "", location, flags=re.I))
        jobs.append(RawJob(
            external_id=job_id, title=title, company=company, location=location,
            url=f"https://www.linkedin.com/jobs/view/{job_id}/", work_mode=mode or ("onsite" if location else None),
        ))
    link_count = len(link_ids) or len(re.findall(r"href=[\"'][^\"']*linkedin\.com", html or "", flags=re.I))
    return ParseResult(parser=KEY, jobs=jobs, is_alert=True, link_count=link_count)
