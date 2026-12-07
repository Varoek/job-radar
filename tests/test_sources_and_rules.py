from datetime import datetime, timedelta, timezone

from app.db import to_ts
from app.ingest import store_jobs
from app.models import RawJob
from app.rules import evaluate_pending, reevaluate_all
from app.sources import COLLECTORS, run_collectors

from conftest import feed_fixture, mock_client

LONG = "Detailed description of the role and the team. " * 8

ROUTES = {
    "remotive.com/api": lambda: feed_fixture("remotive.json"),
    "remoteok.com/api": lambda: feed_fixture("remoteok.json"),
    "jobicy.com/api": lambda: feed_fixture("jobicy.json"),
    "himalayas.app/jobs/api": lambda: feed_fixture("himalayas.json"),
    "arbeitnow.com/api": lambda: feed_fixture("arbeitnow.json"),
    "workingnomads.com/api": lambda: feed_fixture("workingnomads.json"),
    "weworkremotely.com": lambda: feed_fixture("wwr.rss"),
    "problogger.com": lambda: feed_fixture("problogger.rss"),
    "api.adzuna.com": lambda: feed_fixture("adzuna_au.json"),
}


def client():
    return mock_client({k: v() for k, v in ROUTES.items()})


def enable_all(cfg):
    for key in COLLECTORS:
        cfg.sources.setdefault(key, {})["enabled"] = True
    cfg.sources["wwr"]["urls"] = cfg.sources["wwr"]["urls"][:1]
    cfg.sources["jobicy"]["queries"] = [{}]
    cfg.sources["himalayas"]["pages"] = 1
    cfg.sources["custom_rss"]["enabled"] = False
    cfg.sources["adzuna"]["searches"] = [{"profile": "partner", "country": "au", "what": "contract manager"}]


def test_each_collector_parses_its_fixture(cfg, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    enable_all(cfg)
    c = client()
    got = {key: col.collect(cfg, c) for key, col in COLLECTORS.items() if key != "custom_rss"}
    assert [j.title for j in got["remotive"]] == ["Cloud Support Engineer", "DevOps Engineer"]
    assert got["remotive"][1].remote_region == "USA Only"
    assert len(got["remoteok"]) == 1 and got["remoteok"][0].salary_min == 30000      # legal notice skipped
    assert got["jobicy"][0].remote_region == "APAC" and got["jobicy"][0].currency == "USD"
    assert got["himalayas"][0].remote_region == "Indonesia"
    assert [j.title for j in got["arbeitnow"]] == ["Linux System Administrator"]      # non-remote skipped
    assert got["workingnomads"][0].title == "Proofreader"
    assert (got["wwr"][0].company, got["wwr"][0].title) == ("Nimbus Hosting", "Infrastructure Engineer")
    assert got["wwr"][1].remote_region == "USA Only"
    assert got["problogger"][0].title == "Blog Writer for Travel Site"
    adz = got["adzuna"]
    assert adz[0].hint_profile == "partner" and adz[0].salary_min == 150000 and adz[0].currency == "AUD"
    assert adz[1].salary_min is None                                                  # predicted salary ignored


def test_run_collectors_isolates_failures_and_records_health(cfg, conn, monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    enable_all(cfg)
    routes = {k: v() for k, v in ROUTES.items()}
    routes["remoteok.com/api"] = (500, "boom")
    results = run_collectors(conn, cfg, client=mock_client(routes))
    assert results["remotive"]["new"] == 2 and results["remotive"]["error"] is None
    assert results["remoteok"]["error"] and results["adzuna"]["error"]              # HTTP 500 / missing key
    health = {r["key"]: r["health"] for r in conn.execute("SELECT key, health FROM sources")}
    assert health["remotive"] == "ok" and health["remoteok"] == "error" and health["adzuna"] == "error"
    # second run: nothing new, sightings de-duplicate
    again = run_collectors(conn, cfg, only="remotive", client=client())
    assert again["remotive"] == {"fetched": 2, "new": 0, "error": None}


def _eval(conn, profile, track, title):
    return conn.execute(
        """SELECT e.* FROM evaluations e JOIN jobs j ON j.id=e.job_id
           WHERE e.profile_key=? AND e.track=? AND j.title=?""", (profile, track, title)).fetchone()


def test_rules_on_feed_jobs(cfg, conn, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    enable_all(cfg)
    run_collectors(conn, cfg, client=client())
    stats = evaluate_pending(conn, cfg)
    assert stats["jobs"] > 0

    ok = _eval(conn, "varoek", "career", "Cloud Support Engineer")
    assert ok["status"] == "pass" and ok["inbox"] == "remote" and ok["remote_eligible"] == "yes"
    assert ok["below_minimum"] == 0 and ok["rule_score"] >= 70 and ok["ai_status"] == "pending"

    us = _eval(conn, "varoek", "career", "DevOps Engineer")
    assert us["status"] == "drop" and "Indonesia" in us["rule_reasons"]

    assert _eval(conn, "varoek", "career", "Site Reliability Engineer")["status"] == "drop"
    assert _eval(conn, "varoek", "career", "Solutions Engineer")["role_family"] == "Presales & solutions engineering"
    assert _eval(conn, "varoek", "side", "AI Trainer - Indonesian")["status"] == "pass"
    assert _eval(conn, "partner", "side", "Content Writer")["status"] == "pass"
    assert _eval(conn, "partner", "side", "Proofreader")["role_family"] == "Editing & proofreading"
    # career and side never mix: a writing gig is not in Partner's career track
    assert _eval(conn, "partner", "career", "Content Writer") is None
    # Europe-only remote job is not workable from Indonesia
    assert _eval(conn, "varoek", "career", "Linux System Administrator")["status"] == "drop"

    perth = _eval(conn, "partner", "career", "Contracts Manager")
    assert perth["status"] == "pass" and perth["inbox"] == "onsite" and perth["below_minimum"] == 0
    kal = _eval(conn, "partner", "career", "Procurement Manager")
    assert kal["status"] == "drop" and "target cities" in kal["rule_reasons"]
    # Adzuna search was Partner's: the job is not evaluated for Varoek
    assert _eval(conn, "varoek", "career", "Contracts Manager") is None


def _job(ext, title, company, location, **kw):
    kw.setdefault("description", LONG)
    return RawJob(external_id=ext, title=title, company=company, location=location,
                  url=f"https://example.com/{ext}", **kw)


def test_onsite_rules_group_routing_and_salary(cfg, conn):
    now = datetime.now(timezone.utc)
    jobs = [
        _job("a1", "Contract Manager", "PT Maju Bersama", "Jakarta Selatan, Jakarta Raya", hint_profile="partner"),
        _job("a2", "Procurement Manager", "PT Acme Energy Jaya Agung", "Jakarta", hint_profile="partner"),
        _job("a3", "Supply Chain Manager", "Sample Globe Pvt Ltd", "Singapore", hint_profile="partner"),
        _job("a4", "Procurement Manager", "PT Murah Sekali", "Surabaya", hint_profile="partner",
             salary_text="Rp 15.000.000 per month"),
        _job("a5", "Procurement Manager", "PT Lumayan", "Balikpapan", hint_profile="partner",
             salary_text="Rp 30.000.000 per month"),
        _job("a6", "Contract Manager", "Old Co", "Jakarta", hint_profile="partner", posted_at=now - timedelta(days=20)),
        _job("a7", "Contract Manager", "KL Sdn Bhd", "Kuala Lumpur", hint_profile="partner"),
        _job("a8", "Procurement Manager (Internship)", "PT Magang", "Jakarta", hint_profile="partner"),
        _job("a9", "Head Chef", "Resto", "Jakarta", hint_profile="partner"),
        _job("b1", "IT Support Engineer", "PT Awan", "Jakarta", hint_profile="varoek"),
        _job("b2", "Procurement Manager", "PT Acme Energy Jaya Agung", "Jakarta", hint_profile="varoek"),
    ]
    store_jobs(conn, cfg, "test", jobs)
    evaluate_pending(conn, cfg)

    assert _eval(conn, "partner", "career", "Contract Manager")["status"] in ("pass", "drop")
    rows = {r["company"]: r for r in conn.execute(
        """SELECT e.*, j.company FROM evaluations e JOIN jobs j ON j.id=e.job_id
           WHERE e.profile_key='partner' AND e.track='career'""")}
    assert rows["PT Maju Bersama"]["status"] == "pass" and rows["PT Maju Bersama"]["rule_score"] >= 75
    # employer group: routed to the group page, exact match
    assert (rows["PT Acme Energy Jaya Agung"]["status"], rows["PT Acme Energy Jaya Agung"]["group_match"]) == ("group", "exact")
    assert rows["PT Acme Energy Jaya Agung"]["ai_status"] == "none"
    # "India" vs "Employer": held as a possible match, not silently dropped
    assert (rows["Sample Globe Pvt Ltd"]["status"], rows["Sample Globe Pvt Ltd"]["group_match"]) == ("group", "possible")
    # 15 jt vs 35 jt minimum = 57% below -> flagged AND hidden; 30 jt = 14% below -> flagged, still visible
    assert rows["PT Murah Sekali"]["below_minimum"] == 1 and rows["PT Murah Sekali"]["hidden"] == 1
    assert rows["PT Lumayan"]["below_minimum"] == 1 and rows["PT Lumayan"]["hidden"] == 0
    assert rows["Old Co"]["status"] == "drop" and "stale" in rows["Old Co"]["rule_reasons"]
    assert rows["KL Sdn Bhd"]["status"] == "drop" and "disabled" in rows["KL Sdn Bhd"]["rule_reasons"]
    assert rows["PT Magang"]["status"] == "drop" and "blocked" in rows["PT Magang"]["rule_reasons"]
    assert "Resto" not in rows                               # no target-role keyword: no row at all
    # the group applies to Partner only; Varoek has no procurement keywords so nothing is stored for him
    assert _eval(conn, "varoek", "career", "IT Support Engineer")["status"] == "pass"

    # "Not employer group - move to inbox": whitelist the company, re-evaluate -> it passes
    conn.execute("INSERT INTO company_overrides VALUES('employer','sample globe pvt',?,?)", ("not_member", to_ts(now)))
    reevaluate_all(conn, cfg)
    moved = conn.execute("""SELECT e.status FROM evaluations e JOIN jobs j ON j.id=e.job_id
                            WHERE j.company LIKE 'Sample Globe%' AND e.profile_key='partner'""").fetchone()
    assert moved["status"] == "pass"


def test_missing_salary_does_not_lower_score(cfg, conn):
    store_jobs(conn, cfg, "test", [
        _job("s1", "Contract Manager", "PT Tanpa Gaji", "Jakarta", hint_profile="partner"),
        _job("s2", "Contract Manager", "PT Gaji Bagus", "Jakarta", hint_profile="partner",
             salary_text="Rp 40.000.000 per month"),
    ])
    evaluate_pending(conn, cfg)
    scores = {r["company"]: r["rule_score"] for r in conn.execute(
        "SELECT j.company, e.rule_score FROM evaluations e JOIN jobs j ON j.id=e.job_id")}
    assert scores["PT Gaji Bagus"] - scores["PT Tanpa Gaji"] == 5      # bonus for meeting the minimum, no penalty
    assert conn.execute("SELECT SUM(below_minimum) s FROM evaluations").fetchone()["s"] == 0


def test_dedupe_across_sources(cfg, conn):
    store_jobs(conn, cfg, "email:jobstreet", [_job("x1", "Infrastructure Engineer", "PT Password Solusi Sistem",
                                                    "Jakarta Barat, Jakarta Raya", description="")])
    store_jobs(conn, cfg, "email:linkedin", [_job("999", "Infrastructure Engineer", "Password Solusi Sistem, PT",
                                                   "Jakarta, Indonesia")])
    store_jobs(conn, cfg, "email:indeed", [_job("abc", "Infrastructure  Engineer (ID: 123)", "PT. Password Solusi Sistem",
                                                 "Jakarta")])
    assert conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"] == 1
    assert conn.execute("SELECT COUNT(*) c FROM job_sightings").fetchone()["c"] == 3
    # the richer copy upgraded the thin one
    assert conn.execute("SELECT thin_data FROM jobs").fetchone()["thin_data"] == 0
