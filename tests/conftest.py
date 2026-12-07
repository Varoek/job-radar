import os
import sys
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_config  # noqa: E402
from app.db import connect, init_db  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def feed_fixture(name: str) -> str:
    """Feed fixtures carry date placeholders so they are always 'fresh'."""
    now = datetime.now(timezone.utc)
    text = (FIXTURES / "feeds" / name).read_text(encoding="utf-8")
    return (text.replace("__NOW__", now.strftime("%Y-%m-%dT%H:%M:%S"))
                .replace("__EPOCH__", str(int(time.time())))
                .replace("__RFC__", format_datetime(now)))


def email_fixture(name: str) -> bytes:
    return (FIXTURES / "emails" / name).read_bytes()


def mock_client(routes: dict) -> httpx.Client:
    """routes: {url substring: body str | (status, body) | callable(request) -> httpx.Response}"""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for needle, reply in routes.items():
            if needle in url:
                if callable(reply):
                    return reply(request)
                status, body = reply if isinstance(reply, tuple) else (200, reply)
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="not mocked: " + url)
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBRADAR_TESTING", "1")
    monkeypatch.setenv("JOBRADAR_NO_SCHEDULER", "1")
    for var in ("OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_PARTNER", "TELEGRAM_CHAT_VAROEK",
                "JOBRADAR_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    config = load_config(ROOT / "config" / "config.example.yaml")
    config.app.data_dir = str(tmp_path)
    config.app.require_data_marker = False
    config.app.base_url = "http://testserver"        # tests talk plain HTTP; https would make the cookie Secure
    return config


@pytest.fixture
def conn(cfg):
    init_db(cfg.db_path)
    c = connect(cfg.db_path)
    yield c
    c.commit()
    c.close()
