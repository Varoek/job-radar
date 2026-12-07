"""Collector base class and small parsing helpers."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional

import httpx

from ..config import Config
from ..models import RawJob


class Collector:
    key: str = ""
    label: str = ""
    kind: str = "api"            # api | feed
    default_mode: Optional[str] = "remote"
    attribution: str = ""        # shown on the Sources page (link-back terms)

    def collect(self, cfg: Config, client: httpx.Client) -> list[RawJob]:  # pragma: no cover - interface
        raise NotImplementedError

    def opts(self, cfg: Config) -> dict[str, Any]:
        return cfg.source_cfg(self.key)


def parse_date(value: Any) -> Optional[datetime]:
    """Accepts epoch seconds/millis, ISO 8601 or RFC 822 strings."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        num = float(value)
        if num > 1e12:
            num /= 1000
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        return None


def as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value)]


def get_json(client: httpx.Client, url: str, **kwargs: Any) -> Any:
    resp = client.get(url, **kwargs)
    resp.raise_for_status()
    return resp.json()
