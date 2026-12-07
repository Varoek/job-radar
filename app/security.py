"""Password hashing (argon2) and server-side sessions."""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import Config
from .db import to_ts, utcnow

_ph = PasswordHasher()
COOKIE = "jobradar_session"


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored: str, password: str) -> bool:
    try:
        return _ph.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def set_password(conn: sqlite3.Connection, cfg: Config, username: str, password: str) -> None:
    user = next((u for u in cfg.users if u.username == username), None)
    if not user:
        raise ValueError(f"user '{username}' is not listed in config.yaml")
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    conn.execute(
        """INSERT INTO users(username,password_hash,profile_key,created_at) VALUES(?,?,?,?)
           ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash, profile_key=excluded.profile_key""",
        (username, hash_password(password), user.profile, utcnow()))
    conn.execute("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (username,))


def ensure_users(conn: sqlite3.Connection, cfg: Config) -> list[str]:
    """Create users from config on first start, using the initial password env vars."""
    created = []
    for u in cfg.users:
        row = conn.execute("SELECT id FROM users WHERE username=?", (u.username,)).fetchone()
        if row:
            conn.execute("UPDATE users SET profile_key=? WHERE id=?", (u.profile, row["id"]))
            continue
        initial = os.environ.get(u.password_env, "")
        if len(initial) >= 8:
            set_password(conn, cfg, u.username, initial)
            created.append(u.username)
    return created


def login(conn: sqlite3.Connection, cfg: Config, username: str, password: str) -> Optional[str]:
    row = conn.execute("SELECT id, password_hash, profile_key FROM users WHERE username=?",
                       (username.strip().lower(),)).fetchone()
    if not row or not verify_password(row["password_hash"], password):
        return None
    if row["profile_key"] not in cfg.profiles:          # profile switched off in config.yaml
        return None
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=cfg.app.session_days)
    conn.execute("INSERT INTO sessions(token_hash,user_id,csrf,expires_at) VALUES(?,?,?,?)",
                 (_token_hash(token), row["id"], secrets.token_urlsafe(24), to_ts(expires)))
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (utcnow(),))
    return token


def current_user(conn: sqlite3.Connection, token: Optional[str]) -> Optional[sqlite3.Row]:
    if not token:
        return None
    return conn.execute(
        """SELECT u.id, u.username, u.profile_key, s.csrf FROM sessions s JOIN users u ON u.id=s.user_id
           WHERE s.token_hash=? AND s.expires_at > ?""",
        (_token_hash(token), utcnow())).fetchone()


def logout(conn: sqlite3.Connection, token: Optional[str]) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))
