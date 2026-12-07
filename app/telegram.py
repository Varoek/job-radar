"""Minimal Telegram Bot API client (sendMessage only)."""
from __future__ import annotations

import os
from typing import Optional

import httpx

API = "https://api.telegram.org"
LIMIT = 3900


def bot_token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def chat_id_for(env_name: str) -> str:
    return os.environ.get(env_name, "").strip()


def split_message(text: str, limit: int = LIMIT) -> list[str]:
    """Split on line boundaries so HTML tags (one per line) never get cut."""
    chunks, current = [], ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > limit and current:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def send(chat_id: str, text: str, silent: bool = False, client: Optional[httpx.Client] = None) -> tuple[bool, str]:
    """-> (ok, error message). Never raises."""
    token = bot_token()
    if not token or not chat_id:
        return False, "TELEGRAM_BOT_TOKEN or chat id not set"
    own = client is None
    client = client or httpx.Client(timeout=20)
    try:
        for chunk in split_message(text):
            resp = client.post(f"{API}/bot{token}/sendMessage", json={
                "chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                "disable_web_page_preview": True, "disable_notification": silent})
            if resp.status_code != 200:
                return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        return True, ""
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        if own:
            client.close()
