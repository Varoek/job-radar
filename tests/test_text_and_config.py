from pathlib import Path

import pytest
import yaml

from app.companymatch import match_group
from app.config import Config, load_config
from app.pii import strip_pii
from app.textutil import (company_norm, detect_work_mode, match_market, monthly, parse_salary,
                          remote_eligibility)

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads(cfg):
    assert set(cfg.profiles) == {"partner", "varoek"}
    assert cfg.app.port == 8090
    assert cfg.markets["malaysia"].enabled is False
    assert cfg.profiles["partner"].discreet == "spoiler"
    assert cfg.profiles["varoek"].discreet == "off"
    assert cfg.ai.grade_thin_jobs is False


def test_config_rejects_unknown_profile():
    raw = yaml.safe_load((ROOT / "config" / "config.example.yaml").read_text())
    raw["users"][0]["profile"] = "nobody"
    with pytest.raises(ValueError):
        Config.model_validate(raw)


def test_cv_placeholder_files_exist(cfg):
    for pk, p in cfg.profiles.items():
        for cv in p.cv_versions:
            assert "PLACEHOLDER" in cfg.cv_text(pk, cv.key)


@pytest.mark.parametrize("text,expected", [
    ("Rp\xa09.000.000 – Rp\xa013.000.000 per month", (9_000_000, 13_000_000, "IDR", "month")),
    ("Rp. 8.000.000 - Rp. 12.000.000 a month", (8_000_000, 12_000_000, "IDR", "month")),
    ("Rp. 547.000 - Rp. 600.000 an hour", (547_000, 600_000, "IDR", "hour")),
    ("IDR 15 juta", (15_000_000, 15_000_000, "IDR", "month")),
    ("$150,000 – $170,000 per year", (150_000, 170_000, "USD", "year")),
    ("A$120k – A$140k p.a.", (120_000, 140_000, "AUD", "year")),
    ("S$9,000 monthly", (9_000, 9_000, "SGD", "month")),
    ("$2,500 - $3,500 per month", (2_500, 3_500, "USD", "month")),
])
def test_parse_salary(text, expected):
    s = parse_salary(text)
    assert (s["min"], s["max"], s["currency"], s["period"]) == expected


def test_parse_salary_needs_a_currency():
    assert parse_salary("3 years of experience") is None
    assert parse_salary("") is None


def test_monthly_conversion():
    assert monthly(120_000, "year") == 10_000
    assert monthly(10, "hour") == 1600


def test_match_market(cfg):
    assert match_market("Jakarta Selatan, Jakarta Raya", cfg.markets)[:2] == ("indonesia", "Jakarta")
    assert match_market("BSD City, Tangerang", cfg.markets)[1] == "Jakarta"
    assert match_market("Perth WA", cfg.markets)[:2] == ("australia", "Perth")
    assert match_market("Kuala Lumpur", cfg.markets)[0] == "malaysia"
    assert match_market("Bandung, Indonesia", cfg.markets) == ("indonesia", None, "Indonesia")
    assert match_market("Berlin", cfg.markets) == (None, None, None)


def test_work_mode():
    assert detect_work_mode("Jakarta (Hybrid)") == "hybrid"
    assert detect_work_mode("Remote") == "remote"
    assert detect_work_mode("Jakarta Raya") is None


def test_remote_eligibility(cfg):
    allowed, blocks = cfg.rules.remote_allowed_regions, cfg.rules.remote_block_patterns
    assert remote_eligibility("Worldwide", "", allowed, blocks)[0] == "yes"
    assert remote_eligibility("APAC", "", allowed, blocks)[0] == "yes"
    assert remote_eligibility("USA Only", "", allowed, blocks)[0] == "no"
    assert remote_eligibility("", "This role is US only.", allowed, blocks)[0] == "no"
    assert remote_eligibility("", "You must reside in the United States", allowed, blocks)[0] == "no"
    assert remote_eligibility("", "Work with a friendly team", allowed, blocks)[0] == "unknown"


def test_company_group_token_matching(cfg):
    employer = cfg.company_groups["employer"]
    assert match_group("PT Acme Energy Jaya Agung", employer) == "exact"
    assert match_group("PT Globex Engineering Tbk", employer) == "exact"
    assert match_group("Acme Energy", employer) == "exact"
    # "India" only LOOKS like "Employer": a possible match, never an exact one
    assert match_group("Sample Globe Pvt Ltd", employer) == "possible"
    assert match_group("PT Indah Kiat Pulp & Paper", employer) is None
    assert match_group("Kyndryl", employer) is None
    assert company_norm("PT. Solusi Sinergi Digital, Tbk (Surge)") == "solusi sinergi digital surge"


def test_strip_pii():
    text = ("Jane Doe\nEmail: jane.doe@example.com\nPhone: +62 812-3456-7890\nAddress: Jl. Mawar 1, Balikpapan\n"
            "linkedin.com/in/janedoe\n"
            "Supply Chain Manager at Acme Energy Jaya Agung, 2018 - 2026. Managed Rp 35.000.000 budgets; call 081234567890.")
    out = strip_pii(text, names=["Jane Doe", "Jane"], extra_terms=["Acme Energy Jaya Agung"])
    for leaked in ("jane", "example.com", "812-3456", "Mawar", "linkedin.com", "acmeenergy", "081234567890"):
        assert leaked.lower() not in out.lower()
    assert "2018 - 2026" in out and "Supply Chain Manager" in out and "35.000.000" in out


def test_profile_can_be_switched_off(tmp_path):
    """Varoek-only start: Partner off removes her login, Gmail label, watchlist items and group page."""
    import yaml
    from app.config import load_config
    from conftest import ROOT
    raw = yaml.safe_load((ROOT / "config" / "config.example.yaml").read_text(encoding="utf-8"))
    raw["profiles"]["partner"]["enabled"] = False
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    cfg = load_config(path)
    assert list(cfg.profiles) == ["varoek"] and cfg.disabled_profiles == ["partner"]
    assert [u.username for u in cfg.users] == ["varoek"]
    assert [f.name for f in cfg.email.folders] == ["varoek", "INBOX"]
    assert cfg.email.subject_prefixes["W"] == "partner"          # "W -" mail is still recognised and then ignored
    assert all(w.profile == "varoek" for w in cfg.watchlist)
    assert cfg.company_groups["employer"].applies_to == []
    raw["profiles"]["varoek"]["enabled"] = False
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="every profile is disabled"):
        load_config(path)


def test_switched_off_profile_gets_no_jobs_and_cannot_log_in(cfg, conn, monkeypatch):
    from datetime import datetime, timezone
    from app.config import _drop_disabled_profiles
    from app.ingest import store_jobs
    from app.models import RawJob
    from app.rules import evaluate_pending
    from app.security import login, set_password
    set_password(conn, cfg, "partner", "partner-pass-123")          # an account that existed before she was switched off
    cfg.profiles["partner"].enabled = False
    _drop_disabled_profiles(cfg)
    now = datetime.now(timezone.utc)
    store_jobs(conn, cfg, "test", [
        RawJob(external_id="a", title="Contract Manager", company="PT A", location="Jakarta", url="https://e.com/a",
               posted_at=now, work_mode="onsite"),                                       # matches only Partner
        RawJob(external_id="b", title="Contract Manager", company="PT B", location="Jakarta", url="https://e.com/b",
               posted_at=now, work_mode="onsite", hint_profile="partner"),                 # from her Gmail label
        RawJob(external_id="c", title="IT Support Engineer", company="PT C", location="Jakarta", url="https://e.com/c",
               posted_at=now, work_mode="onsite"),
    ])
    evaluate_pending(conn, cfg)
    assert {r["profile_key"] for r in conn.execute("SELECT profile_key FROM evaluations")} == {"varoek"}
    assert login(conn, cfg, "partner", "partner-pass-123") is None
