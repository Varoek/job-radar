"""AI grading: strict JSON, retries, fallback to the rule score, daily cap, cost log, PII stripping.

The model is replaced by an httpx mock transport; nothing here touches the network.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.grader import Grade, _extract_json, build_messages, calls_today, cost_this_month, grade_pending
from app.ingest import store_jobs
from app.models import RawJob
from app.pii import strip_pii
from app.rules import evaluate_pending

LONG = "We need someone to own contract lifecycle management across the supply chain function. " * 5

GOOD = {
    "score": 86, "track": "career", "work_mode": "on-site", "city": "Jakarta", "country": "Indonesia",
    "remote_eligible_from_indonesia": "unknown", "seniority_match": "match", "role_family": "Contract management",
    "salary_min": None, "salary_max": None, "currency": None, "period": None, "below_minimum": False,
    "visa_flags": [], "reason": "Strong contract management match at manager level.", "red_flags": [],
    "best_cv_version": "procurement_contracts",
}


def reply(content, status=200, usage=None):
    body = {"choices": [{"message": {"content": content if isinstance(content, str) else json.dumps(content)}}],
            "usage": usage or {"prompt_tokens": 1000, "completion_tokens": 200}}
    return httpx.Response(status, json=body)


class FakeModel:
    """Scripted OpenRouter: answers come from a list (last one repeats). Records every request."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[dict] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        self.headers.append(request.headers)
        answer = self.answers[min(len(self.requests) - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def _job(ext, title, company="PT Maju Bersama", location="Jakarta", profile="partner", mode="onsite", desc=LONG, **kw):
    return RawJob(external_id=ext, title=title, company=company, location=location, url=f"https://example.com/{ext}",
                  description=desc, posted_at=datetime.now(timezone.utc), work_mode=mode, hint_profile=profile, **kw)


@pytest.fixture
def ai(cfg, conn, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    cfg.ai.enabled = True
    cfg.ai.max_retries = 2
    cfg.ai.daily_cap_calls = 60
    cfg.ai.max_calls_per_run = 30
    cfg.ai.price_in_per_mtok_usd = 0.30
    cfg.ai.price_out_per_mtok_usd = 1.20
    return cfg


def seed(conn, cfg, jobs):
    store_jobs(conn, cfg, "test", jobs)
    evaluate_pending(conn, cfg)
    conn.commit()


def evals(conn, profile="partner"):
    return {r["title"]: r for r in conn.execute(
        """SELECT e.*, j.title, j.salary_min AS job_salary_min, j.currency AS job_currency
           FROM evaluations e JOIN jobs j ON j.id=e.job_id WHERE e.profile_key=? AND e.track='career'""", (profile,))}


# ---------------------------------------------------------------- happy path
def test_valid_grade_is_applied_and_call_is_logged(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 1 and stats["failed"] == 0 and not stats["capped"]
    ev = evals(conn)["Contract Manager"]
    assert ev["ai_status"] == "ok" and ev["ai_score"] == 86 and ev["final_score"] == 86
    assert ev["reason"].startswith("Strong contract") and ev["seniority_match"] == "match"
    assert ev["best_cv_version"] == "procurement_contracts"
    call = conn.execute("SELECT * FROM ai_calls").fetchone()
    assert (call["status"], call["attempt"], call["prompt_tokens"], call["completion_tokens"]) == ("ok", 1, 1000, 200)
    # 1000 in at $0.30/M + 200 out at $1.20/M
    assert call["est_cost_usd"] == pytest.approx(0.00054)
    assert cost_this_month(conn, ai) == (1, 0.0005)
    # request shape: configured model, JSON mode, key in the header
    req = model.requests[0]
    assert req["model"] == ai.ai.model and req["response_format"] == {"type": "json_object"}
    assert model.headers[0]["authorization"] == "Bearer sk-or-test-key"


def test_provider_routing_is_passed_through_when_configured(ai, conn):
    ai.ai.provider = {"data_collection": "deny"}
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply(GOOD))
    grade_pending(conn, ai, model.client)
    assert model.requests[0]["provider"] == {"data_collection": "deny"}


# ------------------------------------------------------- validation and retry
def test_invalid_json_is_retried_then_accepted(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply("Sure! Here is my assessment of the role."), reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 1
    statuses = [r["status"] for r in conn.execute("SELECT status FROM ai_calls ORDER BY id")]
    assert statuses == ["invalid_json", "ok"]
    # the retry tells the model what was wrong
    assert "not valid" in model.requests[1]["messages"][-1]["content"]


def test_schema_violation_counts_as_invalid(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    bad = dict(GOOD)
    del bad["score"]                                   # required field missing
    model = FakeModel(reply(bad), reply(GOOD))
    grade_pending(conn, ai, model.client)
    assert [r["status"] for r in conn.execute("SELECT status FROM ai_calls ORDER BY id")] == ["invalid_json", "ok"]


def test_job_keeps_rule_score_when_model_never_returns_valid_json(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    rule_score = evals(conn)["Contract Manager"]["rule_score"]
    model = FakeModel(reply("not json at all"))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 0 and stats["failed"] == 1
    assert len(model.requests) == 3                    # first try + max_retries (2)
    ev = evals(conn)["Contract Manager"]
    assert ev["ai_status"] == "failed" and ev["ai_score"] is None
    assert ev["final_score"] == rule_score and ev["status"] == "pass"     # still in the inbox with its rule score


def test_http_error_is_retried_and_logged(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(httpx.Response(503, text="upstream busy"), httpx.ConnectError("no route"), reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 1
    rows = conn.execute("SELECT status, error FROM ai_calls ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["http_error", "http_error", "ok"]
    assert "503" in rows[0]["error"] and "ConnectError" in rows[1]["error"]


@pytest.mark.parametrize("status,hint", [(401, "key"), (402, "credit"), (404, "ai.model")])
def test_setup_errors_stop_the_run_without_burning_calls(ai, conn, status, hint):
    """A wrong key, no credit or a wrong model slug must not mark jobs failed or eat the daily cap."""
    seed(conn, ai, [_job("g1", "Contract Manager"), _job("g2", "Contracts Manager", company="PT Dua")])
    model = FakeModel(httpx.Response(status, json={"error": {"message": "rejected"}}))
    stats = grade_pending(conn, ai, model.client)
    assert len(model.requests) == 1                                   # one call, no retries, second job untouched
    assert stats["graded"] == 0 and stats["failed"] == 0
    assert str(status) in stats["config_error"] and hint in stats["config_error"]
    assert {r["ai_status"] for r in evals(conn).values()} == {"pending"}
    assert json.loads(conn.execute("SELECT value FROM kv WHERE key='ai:config_error'").fetchone()["value"])["error"]
    # once the setting is fixed, the same jobs are graded and the error marker is cleared
    fixed = grade_pending(conn, ai, FakeModel(reply(GOOD)).client)
    assert fixed["graded"] == 2 and fixed["config_error"] is None
    assert conn.execute("SELECT COUNT(*) c FROM kv WHERE key='ai:config_error'").fetchone()["c"] == 0


def test_failed_jobs_are_retried_on_a_later_day_only(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    assert grade_pending(conn, ai, FakeModel(reply("garbage")).client)["failed"] == 1
    good = FakeModel(reply(GOOD))
    assert grade_pending(conn, ai, good.client)["graded"] == 0 and good.requests == []     # same day: left alone
    conn.execute("UPDATE ai_calls SET created_at='2020-01-01T00:00:00Z'")                  # pretend it was earlier
    assert grade_pending(conn, ai, good.client)["graded"] == 1


def test_lenient_parsing_of_common_model_quirks():
    wrapped = "```json\n" + json.dumps({**GOOD, "score": "91.6", "red_flags": "commission only",
                                        "visa_flags": None, "below_minimum": "yes", "salary_min": "unknown",
                                        "work_mode": "Hybrid"}) + "\n```"
    g = Grade.model_validate(_extract_json(wrapped))
    assert g.score == 92 and g.red_flags == ["commission only"] and g.visa_flags == []
    assert g.below_minimum is True and g.salary_min is None and g.work_mode == "hybrid"
    assert Grade.model_validate({"score": 250}).score == 100 and Grade.model_validate({"score": -3}).score == 0
    assert len(Grade.model_validate({"score": 50, "reason": "x" * 900}).reason) == 300
    with pytest.raises(ValueError):
        _extract_json("no braces here")


def test_unknown_cv_version_from_model_is_ignored(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    grade_pending(conn, ai, FakeModel(reply({**GOOD, "best_cv_version": "made_up_cv"})).client)
    assert evals(conn)["Contract Manager"]["best_cv_version"] is None


# ------------------------------------------------------------------ the cap
def test_daily_cap_stops_grading_and_rest_keep_rule_score(ai, conn):
    ai.ai.daily_cap_calls = 2
    seed(conn, ai, [_job("g1", "Contract Manager"), _job("g2", "Contracts Manager", company="PT Dua"),
                    _job("g3", "Contract Specialist", company="PT Tiga")])
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 2 and stats["capped"] is True
    assert len(model.requests) == 2 and calls_today(conn, ai) == 2
    states = sorted(r["ai_status"] for r in evals(conn).values())
    assert states == ["ok", "ok", "pending"]
    left = next(r for r in evals(conn).values() if r["ai_status"] == "pending")
    assert left["final_score"] == left["rule_score"]
    # the UI and the Telegram alert read this marker
    today = datetime.now(ai.tz).strftime("%Y-%m-%d")
    assert json.loads(conn.execute("SELECT value FROM kv WHERE key='ai:capped_on'").fetchone()["value"]) == today
    # a second run the same day makes no call at all
    again = grade_pending(conn, ai, model.client)
    assert again["graded"] == 0 and again["capped"] is True and len(model.requests) == 2


def test_retries_count_against_the_cap(ai, conn):
    ai.ai.daily_cap_calls = 2
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply("garbage"))
    stats = grade_pending(conn, ai, model.client)
    assert len(model.requests) == 2 and stats["capped"] is True and stats["graded"] == 0
    # stopped by the cap, not by a real failure: stays pending for tomorrow
    assert evals(conn)["Contract Manager"]["ai_status"] == "pending"


def test_per_run_limit(ai, conn):
    ai.ai.max_calls_per_run = 1
    seed(conn, ai, [_job("g1", "Contract Manager"), _job("g2", "Contracts Manager", company="PT Dua")])
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 1 and stats["capped"] is False and len(model.requests) == 1


def test_best_rule_score_is_graded_first(ai, conn):
    ai.ai.max_calls_per_run = 1
    seed(conn, ai, [_job("g1", "Supply Chain Manager", company="PT Sekunder"),      # secondary family
                    _job("g2", "Contract Manager", company="PT Primer")])           # primary family
    model = FakeModel(reply(GOOD))
    grade_pending(conn, ai, model.client)
    assert "Title: Contract Manager" in model.requests[0]["messages"][1]["content"]


# --------------------------------------------------------- what is not sent
def test_disabled_without_key_or_switch(ai, conn, monkeypatch):
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply(GOOD))
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert grade_pending(conn, ai, model.client)["disabled"] is True
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")
    ai.ai.enabled = False
    assert grade_pending(conn, ai, model.client)["disabled"] is True
    assert model.requests == [] and evals(conn)["Contract Manager"]["ai_status"] == "pending"


def test_thin_email_jobs_are_not_sent_unless_switched_on(ai, conn):
    seed(conn, ai, [_job("g1", "Contract Manager", desc="")])          # alert email: title only
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["skipped_thin"] == 1 and model.requests == []
    ev = evals(conn)["Contract Manager"]
    assert ev["ai_status"] == "skipped_thin" and ev["final_score"] == ev["rule_score"]

    ai.ai.grade_thin_jobs = True
    conn.execute("UPDATE evaluations SET ai_status='pending'")
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 1 and "title only" in model.requests[0]["messages"][1]["content"]


def test_weak_rule_matches_are_not_sent(ai, conn):
    ai.ai.min_rule_score = 95
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["skipped_low"] == 1 and model.requests == []


def test_dropped_group_and_hidden_jobs_are_never_sent(ai, conn):
    seed(conn, ai, [
        _job("g1", "Procurement Manager", company="PT Acme Energy Jaya Agung"),                # employer group
        _job("g2", "Contract Manager", company="KL Sdn Bhd", location="Kuala Lumpur"),    # disabled market
        _job("g3", "Procurement Manager", company="PT Murah", salary_text="Rp 15.000.000 per month"),  # hidden: 57% under
    ])
    model = FakeModel(reply(GOOD))
    stats = grade_pending(conn, ai, model.client)
    assert stats["graded"] == 0 and model.requests == []
    assert conn.execute("SELECT COUNT(*) c FROM ai_calls").fetchone()["c"] == 0


# ------------------------------------------------------------ grade effects
def test_ai_can_rule_out_remote_from_indonesia_and_flag_salary(ai, conn):
    seed(conn, ai, [_job("v1", "Cloud Support Engineer", company="Remote Co", location="Worldwide",
                         profile="varoek", mode="remote", remote_region="Worldwide")])
    answer = {**GOOD, "score": 40, "remote_eligible_from_indonesia": "no", "below_minimum": True,
              "visa_flags": ["citizens/PR only"], "red_flags": ["US payroll only"], "best_cv_version": "infra_cloud",
              "salary_min": 500, "salary_max": 700, "currency": "usd", "period": "month"}
    grade_pending(conn, ai, FakeModel(reply(answer)).client)
    ev = evals(conn, "varoek")["Cloud Support Engineer"]
    assert ev["remote_eligible"] == "no" and ev["hidden"] == 1 and "Indonesia" in ev["hidden_reason"]
    assert ev["below_minimum"] == 1 and json.loads(ev["visa_flags"]) == ["citizens/PR only"]
    assert json.loads(ev["red_flags"]) == ["US payroll only"]
    # a salary the source did not give is filled from the model's reading
    assert ev["job_salary_min"] == 500 and ev["job_currency"] == "USD"


# -------------------------------------------------------------------- PII
def test_strip_pii_removes_contact_details_and_names():
    cv = """Partner Doe
Email: partner.w@example.com
Phone: +62 812-3456-7890
Address: Jl. Mawar No. 5, Balikpapan
LinkedIn: linkedin.com/in/partner-example
Supply Chain Manager at Acme Energy Jaya Agung, 2017 - 2025
Managed Rp 150.000.000 contracts; reach me on 0812 3456 7890 or w@mail.co.id, site https://partner.example.org
Led e-procurement rollout for 1,200 suppliers."""
    out = strip_pii(cv, ["Partner", "Doe"], ["Acme Energy Jaya Agung", "acme energy"])
    for secret in ("Partner", "Doe", "example.com", "mail.co.id", "812", "Jl. Mawar", "linkedin", "Acme Energy",
                   "partner.example.org"):
        assert secret not in out, secret
    # the professional content survives, including years and amounts
    assert "Supply Chain Manager" in out and "2017 - 2025" in out and "1,200 suppliers" in out
    assert "150.000.000" in out
    assert strip_pii("") == "" and strip_pii("plain text", None, None) == "plain text"


def test_prompt_sent_to_model_contains_no_personal_data(ai, conn, tmp_path):
    cv_dir = tmp_path / "cfg" / "cv"
    cv_dir.mkdir(parents=True)
    (cv_dir / "partner_procurement_contracts.md").write_text(
        "Partner \nEmail: partner.w@example.com\nPhone: +62 812-3456-7890\n"
        "Supply Chain Manager at Acme Energy Jaya Agung since 2017. Built the e-procurement system.\n", encoding="utf-8")
    ai.config_dir = str(tmp_path / "cfg")
    ai.pii.names = ["Partner", ""]
    ai.pii.extra_terms = ["Acme Energy Jaya Agung", "acmeenergy", "Employer"]
    ai.profiles["partner"].summary = "Partner , supply chain manager at acmeenergy (employer group), partner.w@example.com."
    seed(conn, ai, [_job("g1", "Contract Manager")])
    model = FakeModel(reply(GOOD))
    grade_pending(conn, ai, model.client)
    sent = json.dumps(model.requests[0])
    for secret in ("Partner", "Doe", "example.com", "3456", "acmeenergy", "Employer"):
        assert secret not in sent, secret
    assert "e-procurement system" in sent                      # the anonymised CV excerpt is included
    assert "Walk-away monthly minimums" in sent and "procurement_contracts" in sent


def test_placeholder_cv_is_not_sent(ai, conn):
    job = None
    seed(conn, ai, [_job("g1", "Contract Manager")])
    job = conn.execute("SELECT * FROM jobs").fetchone()
    cv_file = Path(ai.config_dir) / ai.profiles["partner"].cv_versions[0].file
    assert "PLACEHOLDER" in cv_file.read_text(encoding="utf-8")          # the shipped example file
    user_msg = build_messages(ai, job, "partner", "career")[1]["content"]
    assert "CV excerpt" not in user_msg and "PLACEHOLDER" not in user_msg


def test_long_descriptions_are_truncated(ai, conn):
    ai.ai.max_description_chars = 300
    seed(conn, ai, [_job("g1", "Contract Manager", desc=LONG + "TAILMARKER " * 400)])
    job = conn.execute("SELECT * FROM jobs").fetchone()
    assert "TAILMARKER" not in build_messages(ai, job, "partner", "career")[1]["content"]
