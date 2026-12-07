"""JobStreet (Indonesia) and SEEK (Australia) emails - one shared template.

Both brands belong to SEEK and send the same MJML card layout:
  <a style="display: block" href="tracking-or-job-url">
     <td class="title-with-logo"> Title </td>
     <td> Company </td>
     <div> Location </div> [<div> Salary </div>] [<ul><li>bullets</li></ul>] [<div> Posted </div>]
  </a>

STATUS: JobStreet is tested against a real recommendation email. SEEK reuses
the same card parser but has only a synthetic fixture so far.

The tracking link is opaque (no job id inside), so the stored id is a hash of
title + company + location and the link is kept as-is for the user to click.
"""
from __future__ import annotations

import re
from datetime import datetime
from email.message import EmailMessage

from ..models import ParseResult, RawJob
from ..textutil import detect_work_mode, parse_salary
from .base import age_to_date, clean, soup_of, stable_id

BADGES = re.compile(
    r"^(dibutuhkan segera|gaji profil cocok|baru diposting|urgently hiring|salary match|new to you|"
    r"just posted|posted .*ago|diposting .*lalu|\d+\s*[dhm]\s*ago|expiring soon|segera berakhir|early applicant)",
    re.I)
POSTED = re.compile(r"baru diposting|just posted|posted|diposting|ago|lalu|new to you", re.I)
JOB_ID = re.compile(r"/job/(\d{5,})")


def _is_seek_link(href: str) -> bool:
    return bool(re.search(r"(url\.jobstreet\.com|url\.seek\.com|jobstreet\.com|seek\.com\.au|seek\.co\.nz)", href, re.I))


def parse_cards(html: str, received: datetime, parser_key: str) -> ParseResult:
    soup = soup_of(html)
    jobs: list[RawJob] = []
    seen: set[str] = set()
    link_count = 0
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not _is_seek_link(href):
            continue
        title_td = a.find("td", class_="title-with-logo")
        if title_td is None:
            continue
        link_count += 1
        title = clean(title_td.get_text(" "))
        bullets = [clean(li.get_text(" ")) for li in a.find_all("li")]
        strings = [clean(s) for s in a.stripped_strings]
        strings = [s for s in strings if s and s != "logo"]
        rest = strings[strings.index(title) + 1:] if title in strings else strings[1:]
        company = rest[0] if rest else ""
        location, salary_text, posted_text = "", "", ""
        for s in rest[1:]:
            if s in bullets:
                continue
            if BADGES.match(s):
                if POSTED.search(s):
                    posted_text = s
                continue
            if not salary_text and parse_salary(s):
                salary_text = s
                continue
            if not location:
                location = s
        if not title:
            continue
        m = JOB_ID.search(href)
        ext = m.group(1) if m else stable_id(title, company, location)
        if ext in seen:
            continue
        seen.add(ext)
        jobs.append(RawJob(
            external_id=ext, title=title, company=company, location=location, url=href,
            description="\n".join(f"- {b}" for b in bullets), salary_text=salary_text,
            posted_at=age_to_date(posted_text, received) if posted_text else None,
            work_mode=detect_work_mode(location, title) or "onsite",
        ))
    return ParseResult(parser=parser_key, jobs=jobs, is_alert=True, link_count=link_count)


class _Brand:
    def __init__(self, key: str, label: str, status: str, domains: tuple[str, ...]) -> None:
        self.KEY, self.LABEL, self.STATUS, self.domains = key, label, status, domains

    def matches(self, sender: str, subject: str, msg: EmailMessage) -> bool:
        return any(sender.endswith(d) for d in self.domains)

    def parse(self, msg: EmailMessage, text: str, html: str, received: datetime, subject: str = "") -> ParseResult:
        return parse_cards(html, received, self.KEY)


jobstreet = _Brand("jobstreet", "JobStreet (Indonesia)", "tested with a real recommendation email",
                   ("jobstreet.com", "jobstreet.co.id"))
seek = _Brand("seek", "SEEK (Australia)", "untested - needs real sample (shares the JobStreet template)",
              ("seek.com.au", "seek.co.nz", "seek.com"))
