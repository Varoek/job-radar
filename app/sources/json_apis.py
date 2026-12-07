"""JSON API collectors for remote boards.

Field names follow each provider's public documentation. Every collector is
defensive: a missing field never raises, it just yields an emptier job.
"""
from __future__ import annotations

import httpx

from ..config import Config
from ..models import RawJob
from .base import Collector, as_list, get_json, parse_date


class Remotive(Collector):
    key, label = "remotive", "Remotive"
    attribution = "Jobs are delayed 24h; link back to Remotive; do not republish to other job boards."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        opts = self.opts(cfg)
        jobs: list[RawJob] = []
        categories = opts.get("categories") or [None]
        for cat in categories:
            params = {"limit": opts.get("limit", 150)}
            if cat:
                params["category"] = cat
            data = get_json(client, "https://remotive.com/api/remote-jobs", params=params)
            for j in data.get("jobs", []):
                jobs.append(RawJob(
                    external_id=str(j.get("id")), title=j.get("title", ""), company=j.get("company_name", ""),
                    url=j.get("url", ""), description=j.get("description", ""),
                    posted_at=parse_date(j.get("publication_date")), work_mode="remote",
                    remote_region=j.get("candidate_required_location", "") or "",
                    salary_text=j.get("salary", "") or "", tags=as_list(j.get("tags")) + as_list(j.get("category")),
                ))
        return jobs


class RemoteOK(Collector):
    key, label = "remoteok", "Remote OK"
    attribution = "Link back to the job URL on Remote OK and mention Remote OK as the source."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        data = get_json(client, "https://remoteok.com/api")
        jobs: list[RawJob] = []
        for j in data if isinstance(data, list) else []:
            if not isinstance(j, dict) or not j.get("position"):
                continue                               # first element is the legal notice
            smin, smax = j.get("salary_min") or None, j.get("salary_max") or None
            jobs.append(RawJob(
                external_id=str(j.get("id") or j.get("slug")), title=j.get("position", ""),
                company=j.get("company", ""), url=j.get("url", "") or j.get("apply_url", ""),
                description=j.get("description", ""), posted_at=parse_date(j.get("epoch") or j.get("date")),
                work_mode="remote", remote_region=j.get("location", "") or "",
                salary_min=float(smin) if smin else None, salary_max=float(smax) if smax else None,
                currency="USD" if smin else None, period="year" if smin else None,
                tags=as_list(j.get("tags")),
            ))
        return jobs


class Jobicy(Collector):
    key, label = "jobicy", "Jobicy"
    attribution = "Keep the canonical Jobicy URL and source attribution."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        opts = self.opts(cfg)
        jobs: list[RawJob] = []
        queries = opts.get("queries") or [{}]
        for q in queries:
            params = {"count": opts.get("count", 50)}
            params.update({k: v for k, v in q.items() if v})
            data = get_json(client, "https://jobicy.com/api/v2/remote-jobs", params=params)
            for j in data.get("jobs", []):
                smin, smax = j.get("annualSalaryMin") or j.get("salaryMin"), j.get("annualSalaryMax") or j.get("salaryMax")
                jobs.append(RawJob(
                    external_id=str(j.get("id")), title=j.get("jobTitle", ""), company=j.get("companyName", ""),
                    url=j.get("url", ""), description=j.get("jobDescription", "") or j.get("jobExcerpt", ""),
                    posted_at=parse_date(j.get("pubDate")), work_mode="remote",
                    remote_region=", ".join(as_list(j.get("jobGeo"))),
                    salary_min=float(smin) if smin else None, salary_max=float(smax) if smax else None,
                    currency=(j.get("salaryCurrency") or "USD") if smin else None, period="year" if smin else None,
                    tags=as_list(j.get("jobIndustry")) + as_list(j.get("jobType")),
                ))
        return jobs


class Himalayas(Collector):
    key, label = "himalayas", "Himalayas"
    attribution = "Link back to the job page on Himalayas and name it as the source."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        opts = self.opts(cfg)
        jobs: list[RawJob] = []
        page_size, pages = int(opts.get("page_size", 20)), int(opts.get("pages", 5))
        for page in range(pages):
            data = get_json(client, "https://himalayas.app/jobs/api", params={"limit": page_size, "offset": page * page_size})
            batch = data.get("jobs", [])
            for j in batch:
                smin, smax = j.get("minSalary"), j.get("maxSalary")
                link = j.get("applicationLink") or j.get("guid") or ""
                jobs.append(RawJob(
                    external_id=str(j.get("guid") or link), title=j.get("title", ""),
                    company=j.get("companyName", ""), url=j.get("guid") or link,
                    description=j.get("description", "") or j.get("excerpt", ""),
                    posted_at=parse_date(j.get("pubDate")), work_mode="remote",
                    remote_region=", ".join(as_list(j.get("locationRestrictions"))) or "Worldwide",
                    salary_min=float(smin) if smin else None, salary_max=float(smax) if smax else None,
                    currency=(j.get("currency") or "USD") if smin else None, period="year" if smin else None,
                    tags=as_list(j.get("categories")) + as_list(j.get("seniority")),
                ))
            if len(batch) < page_size:
                break
        return jobs


class Arbeitnow(Collector):
    key, label = "arbeitnow", "Arbeitnow"
    attribution = "Free API; link back to Arbeitnow. Mostly European jobs."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        data = get_json(client, "https://www.arbeitnow.com/api/job-board-api")
        jobs: list[RawJob] = []
        for j in data.get("data", []):
            if not j.get("remote"):
                continue
            jobs.append(RawJob(
                external_id=str(j.get("slug")), title=j.get("title", ""), company=j.get("company_name", ""),
                url=j.get("url", ""), description=j.get("description", ""), posted_at=parse_date(j.get("created_at")),
                work_mode="remote", remote_region=j.get("location", "") or "",
                tags=as_list(j.get("tags")) + as_list(j.get("job_types")),
            ))
        return jobs


class WorkingNomads(Collector):
    key, label = "workingnomads", "Working Nomads"
    attribution = "Public JSON feed; no official terms page found - verify before relying on it."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        data = get_json(client, "https://www.workingnomads.com/api/exposed_jobs/")
        jobs: list[RawJob] = []
        for j in data if isinstance(data, list) else []:
            jobs.append(RawJob(
                external_id=str(j.get("url") or j.get("title")), title=j.get("title", ""),
                company=j.get("company_name", ""), url=j.get("url", ""), description=j.get("description", ""),
                posted_at=parse_date(j.get("pub_date")), work_mode="remote",
                remote_region=j.get("location", "") or "",
                tags=as_list(j.get("tags")) + as_list(j.get("category_name")),
            ))
        return jobs
