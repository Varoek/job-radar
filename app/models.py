"""Plain data carriers shared by collectors, parsers and the ingest step."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class RawJob:
    external_id: str
    title: str
    company: str = ""
    location: str = ""
    url: str = ""
    description: str = ""
    posted_at: Optional[datetime] = None
    work_mode: Optional[str] = None      # remote | hybrid | onsite | None (unknown)
    remote_region: str = ""              # e.g. "Worldwide", "USA only"
    salary_text: str = ""
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    currency: Optional[str] = None
    period: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    hint_profile: Optional[str] = None   # set when the source is profile-specific


@dataclass
class ParseResult:
    parser: str
    jobs: list[RawJob] = field(default_factory=list)
    is_alert: bool = True      # False = recognised, but not a job alert (ignored, no health flag)
    link_count: int = 0        # job-looking links seen in the email
    note: str = ""
    fallback_used: bool = False   # dedicated parser found nothing, generic parser stepped in
