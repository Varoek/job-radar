"""RSS/Atom collectors: We Work Remotely, ProBlogger, Himalayas RSS, generic."""
from __future__ import annotations

import hashlib

import feedparser
import httpx

from ..config import Config
from ..models import RawJob
from .base import Collector, as_list, parse_date


def _entries(client: httpx.Client, url: str) -> list:
    resp = client.get(url)
    resp.raise_for_status()
    return feedparser.parse(resp.content).entries


def _entry_id(entry) -> str:
    raw = entry.get("id") or entry.get("guid") or entry.get("link") or entry.get("title", "")
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


class WeWorkRemotely(Collector):
    key, label, kind = "wwr", "We Work Remotely", "feed"
    attribution = "Public RSS; links must point back to weworkremotely.com."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        jobs: list[RawJob] = []
        for url in self.opts(cfg).get("urls", []):
            for e in _entries(client, url):
                title = e.get("title", "")
                company = ""
                if ":" in title:                      # "Company: Job title"
                    company, title = [p.strip() for p in title.split(":", 1)]
                jobs.append(RawJob(
                    external_id=_entry_id(e), title=title, company=company, url=e.get("link", ""),
                    description=e.get("summary", ""), posted_at=parse_date(e.get("published")),
                    work_mode="remote", remote_region=e.get("region", "") or "",
                    tags=as_list(e.get("category")),
                ))
        return jobs


class GenericRss(Collector):
    """Any plain job feed: title, link, description, pubDate. Used for ProBlogger and extras."""
    kind = "feed"

    def __init__(self, key: str, label: str, attribution: str = "") -> None:
        self.key, self.label, self.attribution = key, label, attribution

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        opts = self.opts(cfg)
        jobs: list[RawJob] = []
        for url in opts.get("urls", []):
            for e in _entries(client, url):
                tags = [t.get("term", "") for t in e.get("tags", []) if t.get("term")]
                jobs.append(RawJob(
                    external_id=_entry_id(e), title=e.get("title", ""), company=e.get("author", "") or "",
                    url=e.get("link", ""), description=e.get("summary", ""),
                    posted_at=parse_date(e.get("published") or e.get("updated")),
                    work_mode=opts.get("work_mode", "remote"), remote_region=opts.get("remote_region", ""),
                    tags=tags,
                ))
        return jobs
