"""Adzuna official API: on-site jobs for Australia and Singapore.

Needs a free developer key (ADZUNA_APP_ID / ADZUNA_APP_KEY in .env). Each
configured search belongs to one profile, so results carry a profile hint.
"""
from __future__ import annotations

import os

import httpx

from ..config import Config
from ..models import RawJob
from .base import Collector, get_json, parse_date


class Adzuna(Collector):
    key, label = "adzuna", "Adzuna (AU / SG)"
    default_mode = "onsite"
    attribution = "Official API with a free key; read Adzuna's terms when registering."

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:
        opts = self.opts(cfg)
        app_id = os.environ.get(opts.get("app_id_env", "ADZUNA_APP_ID"), "")
        app_key = os.environ.get(opts.get("app_key_env", "ADZUNA_APP_KEY"), "")
        if not app_id or not app_key:
            raise RuntimeError("ADZUNA_APP_ID / ADZUNA_APP_KEY are not set in .env")
        jobs: list[RawJob] = []
        for search in opts.get("searches", []):
            country = search["country"]
            params = {
                "app_id": app_id, "app_key": app_key, "what": search["what"],
                "results_per_page": int(opts.get("results_per_page", 30)),
                "max_days_old": int(opts.get("max_days_old", 7)), "sort_by": "date",
                "content-type": "application/json",
            }
            if search.get("where"):
                params["where"] = search["where"]
            data = get_json(client, f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", params=params)
            currency = {"au": "AUD", "sg": "SGD", "gb": "GBP", "us": "USD"}.get(country)
            for j in data.get("results", []):
                loc = j.get("location") or {}
                area = loc.get("area") or []
                location = loc.get("display_name", "")
                if area:
                    location = f"{location}, {area[0]}" if area[0] not in location else location
                smin, smax = j.get("salary_min"), j.get("salary_max")
                predicted = str(j.get("salary_is_predicted", "0")) == "1"
                jobs.append(RawJob(
                    external_id=f"{country}-{j.get('id')}", title=j.get("title", ""),
                    company=(j.get("company") or {}).get("display_name", ""), location=location,
                    url=j.get("redirect_url", ""), description=j.get("description", ""),
                    posted_at=parse_date(j.get("created")),
                    salary_min=float(smin) if smin and not predicted else None,
                    salary_max=float(smax) if smax and not predicted else None,
                    currency=currency if smin and not predicted else None,
                    period="year" if smin and not predicted else None,
                    tags=[(j.get("category") or {}).get("label", "")],
                    hint_profile=search.get("profile"),
                ))
        return jobs
