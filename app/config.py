"""Loads and validates config.yaml. Everything the user tunes lives in that one file.

Secrets never live here: they come from environment variables (.env).
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, model_validator


class AppCfg(BaseModel):
    timezone: str = "Asia/Makassar"
    host: str = "0.0.0.0"
    port: int = 8090
    data_dir: str = "/data"
    require_data_marker: bool = True
    base_url: str = "http://localhost:8090"
    session_days: int = 30
    user_agent: str = "JobRadar/2.0 (private self-hosted job search tool)"


class UserCfg(BaseModel):
    username: str
    profile: str
    password_env: str


class City(BaseModel):
    name: str
    aliases: list[str] = []
    priority: int = 1


class Market(BaseModel):
    enabled: bool = True
    country: str
    country_aliases: list[str] = []
    currency: str
    priority: int = 1
    cities: list[City] = []


class RoleFamily(BaseModel):
    name: str
    priority: Literal["primary", "secondary"] = "primary"
    keywords: list[str]


class Track(BaseModel):
    label: str
    kind: Literal["career", "side"] = "career"
    modes: list[Literal["remote", "onsite"]] = ["remote"]
    markets: list[str] = []
    role_families: list[RoleFamily]
    blocked_keywords: list[str] = []
    # market key -> walk-away monthly amount in that market's currency.
    # key "remote" -> monthly amount in USD.
    salary_min: dict[str, float] = {}


class CVVersion(BaseModel):
    key: str
    label: str
    file: str


class Profile(BaseModel):
    enabled: bool = True     # false = profile is ignored everywhere (no login, inbox, grading, digest, email folder)
    display_name: str
    telegram_chat_env: str
    discreet: Literal["off", "spoiler", "summary_only"] = "off"
    summary: str = ""
    cv_versions: list[CVVersion] = []
    tracks: dict[str, Track]


class CompanyGroup(BaseModel):
    label: str
    applies_to: list[str]
    names: list[str] = []
    tokens: list[str] = []
    fuzzy_threshold: int = 85
    note: str = ""


class FxCfg(BaseModel):
    last_reviewed: str = ""
    rates_to_idr: dict[str, float] = {"IDR": 1}


class ReferenceFigure(BaseModel):
    label: str
    value: str
    note: str = ""


class ReferenceCfg(BaseModel):
    last_reviewed: str = ""
    items: list[ReferenceFigure] = []


class RulesCfg(BaseModel):
    freshness_days_onsite: int = 7
    freshness_days_remote: int = 3
    below_min_hide_gap_pct: float = 30
    remote_allowed_regions: list[str] = []
    remote_block_patterns: list[str] = []
    thin_description_chars: int = 200


class ScoringCfg(BaseModel):
    inbox_min_score: int = 35
    good_match_score: int = 60
    couple_lookback_days: int = 30


class AICfg(BaseModel):
    enabled: bool = True
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = "deepseek/deepseek-chat"
    api_key_env: str = "OPENROUTER_API_KEY"
    daily_cap_calls: int = 60
    max_calls_per_run: int = 30
    min_rule_score: int = 40
    grade_thin_jobs: bool = False
    price_in_per_mtok_usd: float = 0.30
    price_out_per_mtok_usd: float = 1.20
    timeout_seconds: int = 60
    max_retries: int = 2
    max_description_chars: int = 6000
    provider: dict[str, Any] = {}


class EmailFolder(BaseModel):
    name: str
    profile: Optional[str] = None


class EmailCfg(BaseModel):
    enabled: bool = False
    host: str = "imap.gmail.com"
    port: int = 993
    user_env: str = "GMAIL_USER"
    password_env: str = "GMAIL_APP_PASSWORD"
    folders: list[EmailFolder] = []
    subject_prefixes: dict[str, str] = {}
    initial_lookback_days: int = 7
    keep_raw_days: int = 30
    max_messages_per_run: int = 50


class ScheduleCfg(BaseModel):
    enabled: bool = True
    feeds_times: list[str] = ["06:15", "18:15"]
    email_every_minutes: int = 30
    digest_time: str = "07:00"
    backup_time: str = "02:00"
    weekly_note_weekday: int = 0  # 0 = Monday


class DigestCfg(BaseModel):
    career_top: int = 5
    side_top: int = 3
    min_score: int = 50
    max_age_days: int = 4
    alerts_profile: str = "varoek"


class BackupCfg(BaseModel):
    retention_days: int = 14


class WatchItem(BaseModel):
    name: str
    url: str
    profile: str
    track: str = "side"
    note: str = ""


class PiiCfg(BaseModel):
    names: list[str] = []
    extra_terms: list[str] = []


class Config(BaseModel):
    app: AppCfg = AppCfg()
    users: list[UserCfg]
    household_goal_idr_month: float = 0
    fx: FxCfg = FxCfg()
    reference_figures: ReferenceCfg = ReferenceCfg()
    markets: dict[str, Market]
    profiles: dict[str, Profile]
    company_groups: dict[str, CompanyGroup] = {}
    rules: RulesCfg = RulesCfg()
    scoring: ScoringCfg = ScoringCfg()
    ai: AICfg = AICfg()
    sources: dict[str, dict[str, Any]] = {}
    email: EmailCfg = EmailCfg()
    schedule: ScheduleCfg = ScheduleCfg()
    digest: DigestCfg = DigestCfg()
    backup: BackupCfg = BackupCfg()
    watchlist: list[WatchItem] = []
    pii: PiiCfg = PiiCfg()
    config_dir: str = Field(default="", exclude=True)
    disabled_profiles: list[str] = Field(default=[], exclude=True)

    @model_validator(mode="after")
    def _cross_checks(self) -> "Config":
        for u in self.users:
            if u.profile not in self.profiles:
                raise ValueError(f"user {u.username}: unknown profile '{u.profile}'")
        for pk, p in self.profiles.items():
            for tk, t in p.tracks.items():
                for m in t.markets:
                    if m not in self.markets:
                        raise ValueError(f"profile {pk}/{tk}: unknown market '{m}'")
        for gk, g in self.company_groups.items():
            for p in g.applies_to:
                if p not in self.profiles:
                    raise ValueError(f"company_groups.{gk}: unknown profile '{p}'")
        ZoneInfo(self.app.timezone)
        for t in self.schedule.feeds_times + [self.schedule.digest_time, self.schedule.backup_time]:
            h, m = t.split(":")
            if not (0 <= int(h) < 24 and 0 <= int(m) < 60):
                raise ValueError(f"bad time '{t}', expected HH:MM")
        return self

    # --- helpers -------------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app.timezone)

    @property
    def data_path(self) -> Path:
        return Path(self.app.data_dir)

    @property
    def db_path(self) -> Path:
        return self.data_path / "jobradar.db"

    def enabled_markets(self) -> dict[str, Market]:
        return {k: m for k, m in self.markets.items() if m.enabled}

    def source_cfg(self, key: str) -> dict[str, Any]:
        return self.sources.get(key, {})

    def source_enabled(self, key: str) -> bool:
        return bool(self.sources.get(key, {}).get("enabled", False))

    def to_idr(self, amount: float, currency: str) -> Optional[float]:
        rate = self.fx.rates_to_idr.get((currency or "").upper())
        return amount * rate if rate else None

    def convert(self, amount: float, src: str, dst: str) -> Optional[float]:
        idr = self.to_idr(amount, src)
        rate = self.fx.rates_to_idr.get((dst or "").upper())
        if idr is None or not rate:
            return None
        return idr / rate

    def cv_text(self, profile_key: str, cv_key: str) -> str:
        p = self.profiles[profile_key]
        for cv in p.cv_versions:
            if cv.key == cv_key:
                path = Path(self.config_dir) / cv.file
                if path.exists():
                    return path.read_text(encoding="utf-8")
                return f"[CV file not found: {cv.file}]"
        return ""


def config_path() -> Path:
    return Path(os.environ.get("JOBRADAR_CONFIG", "/config/config.yaml"))


def load_config(path: Optional[Path] = None) -> Config:
    path = Path(path) if path else config_path()
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    cfg = Config.model_validate(raw)
    cfg.config_dir = str(path.parent)
    _drop_disabled_profiles(cfg)
    if os.environ.get("JOBRADAR_DATA_DIR"):
        cfg.app.data_dir = os.environ["JOBRADAR_DATA_DIR"]
    return cfg


def _drop_disabled_profiles(cfg: Config) -> None:
    """Remove profiles with enabled: false, and everything that points at them.

    The full file is validated first, so a disabled profile can be switched back on without surprises.
    """
    off = {k for k, p in cfg.profiles.items() if not p.enabled}
    if not off:
        return
    if len(off) == len(cfg.profiles):
        raise ValueError("every profile is disabled; enable at least one in config.yaml")
    cfg.disabled_profiles = sorted(off)
    cfg.profiles = {k: p for k, p in cfg.profiles.items() if k not in off}
    cfg.users = [u for u in cfg.users if u.profile not in off]
    cfg.email.folders = [f for f in cfg.email.folders if f.profile not in off]
    cfg.watchlist = [w for w in cfg.watchlist if w.profile not in off]
    for g in cfg.company_groups.values():
        g.applies_to = [p for p in g.applies_to if p not in off]
    if cfg.digest.alerts_profile in off:
        cfg.digest.alerts_profile = next(iter(cfg.profiles))


@lru_cache(maxsize=1)
def get_config() -> Config:
    return load_config()


def reset_config_cache() -> None:
    get_config.cache_clear()
