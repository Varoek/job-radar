"""Parser tests. Files with `_real` are sanitised real emails; `_synthetic` are hand-built."""
from app.emailparsers import parse_email, parser_catalog
from app.imap_ingest import process_raw, profile_from_prefix

from conftest import email_fixture


def test_jobstreet_real_recommendation_email():
    meta, res = parse_email(email_fixture("jobstreet_recommendations_real.eml"))
    assert meta.sender.endswith("jobstreet.com")
    assert res.parser == "jobstreet" and res.is_alert
    assert len(res.jobs) == 20 and res.link_count == 20
    first = res.jobs[0]
    assert (first.title, first.company, first.location) == (
        "IT Support and Administration", "PT BBN Airlines Indonesia", "Jakarta Raya")
    by_title = {j.title: j for j in res.jobs}
    sec = by_title["Cyber Security Engineer Alibaba"]
    assert sec.company == "PT Karisma Zona Kreatifku" and sec.location == "Jakarta Raya"
    assert "9.000.000" in sec.salary_text and "13.000.000" in sec.salary_text
    assert "BPJS Kesehatan" in sec.description
    assert sec.posted_at is not None                       # "Baru diposting"
    assert by_title["Infrastructure Specialist - Firmware & Vulnerability Management Engineer"].company == "Kyndryl"
    assert by_title["Data & Project Support Section Head"].location == "Jakarta Pusat, Jakarta Raya"
    assert all(j.url.startswith("https://url.jobstreet.com/") and j.work_mode == "onsite" for j in res.jobs)
    assert len({j.external_id for j in res.jobs}) == 20


def test_indeed_real_alert_email():
    meta, res = parse_email(email_fixture("indeed_alert_real.eml"))
    assert res.parser == "indeed" and len(res.jobs) == 18 and res.link_count == 18
    first = res.jobs[0]
    assert first.title == "Operations & Logistics Officer – International Trading"
    assert first.company == "TBK Telecom Co Ltd" and first.work_mode == "remote"
    assert first.external_id == "fef0191597c4d776"
    assert first.url == "https://id.indeed.com/viewjob?jk=fef0191597c4d776"
    assert "8.000.000" in first.salary_text
    by_title = {j.title: j for j in res.jobs}
    assert by_title["Environmental Advisor"].company == "bp"
    assert by_title["Environmental Advisor"].location == "Jakarta"
    assert by_title["Sales Development Representative - PV/Solar and Energy Storage"].work_mode == "hybrid"
    assert by_title["Loss Prevention Officer"].location == "Benoa 80361"
    assert (meta.received - first.posted_at).days == 6     # "6 days ago"


def test_linkedin_real_career_insights_is_not_an_alert():
    _, res = parse_email(email_fixture("linkedin_career_insights_real.eml"))
    assert res.parser == "linkedin"
    assert res.is_alert is False and res.jobs == []


def test_linkedin_synthetic_job_alert():
    _, res = parse_email(email_fixture("linkedin_job_alert_synthetic.eml"))
    assert res.parser == "linkedin" and len(res.jobs) == 4
    j = {x.external_id: x for x in res.jobs}
    assert j["4100000001"].title == "Procurement Governance Manager"
    assert j["4100000001"].company == "PT Contoh Tambang"
    assert j["4100000001"].location == "Jakarta, Jakarta, Indonesia"
    assert j["4100000002"].work_mode == "hybrid"
    assert j["4100000001"].url == "https://www.linkedin.com/jobs/view/4100000001/"   # tracking stripped, never fetched


def test_linkedin_manual_forward_is_unwrapped():
    meta, res = parse_email(email_fixture("linkedin_job_alert_forwarded_synthetic.eml"))
    assert meta.forwarded and meta.sender == "jobalerts-noreply@linkedin.com"
    assert "V – cloud engineer" in meta.subject
    assert [j.title for j in res.jobs] == ["Cloud Infrastructure Engineer", "IT Support Engineer"]
    assert res.jobs[0].company == "PT Awan Contoh"


def test_seek_synthetic_uses_shared_card_parser():
    _, res = parse_email(email_fixture("seek_alert_synthetic.eml"))
    assert res.parser == "seek" and len(res.jobs) == 3
    assert res.jobs[0].external_id == "81000001"
    assert res.jobs[0].location == "Perth WA" and "150,000" in res.jobs[0].salary_text
    assert res.jobs[1].posted_at is not None


def test_generic_fallback_for_unknown_sender():
    _, res = parse_email(email_fixture("glints_alert_synthetic.eml"))
    assert res.parser == "generic:glints"
    assert [j.title for j in res.jobs] == ["IT Support Engineer", "Cloud Engineer (AWS)", "Presales Engineer"]


def test_catalog_marks_untested_parsers():
    notes = {key: status for key, _, status in parser_catalog()}
    assert "untested" in notes["email:seek"] and "real" in notes["email:linkedin"]
    assert "real" in notes["email:jobstreet"] and "real" in notes["email:indeed"]


def test_profile_from_alert_name_prefix(cfg):
    assert profile_from_prefix(cfg, "“W – procurement manager”: 4 new jobs") == "partner"
    assert profile_from_prefix(cfg, "V - cloud engineer: 2 jobs") == "varoek"
    assert profile_from_prefix(cfg, "New jobs for you") is None


def test_process_raw_stores_jobs_and_profile(cfg, conn):
    out = process_raw(conn, cfg, email_fixture("jobstreet_recommendations_real.eml"), folder="varoek", uid=7,
                      folder_profile="varoek")
    assert out["jobs"] == 20 and out["new"] == 20 and out["profile"] == "varoek" and not out["health_flag"]
    again = process_raw(conn, cfg, email_fixture("jobstreet_recommendations_real.eml"), folder="varoek", uid=7,
                        folder_profile="varoek")
    assert again["duplicate"] is True
    assert conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"] == 20
    row = conn.execute("SELECT city, market, work_mode, thin_data FROM jobs WHERE title='Infrastructure Engineer'").fetchone()
    assert (row["city"], row["market"], row["work_mode"], row["thin_data"]) == ("Jakarta", "indonesia", "onsite", 1)
    hints = {r["hint_profile"] for r in conn.execute("SELECT DISTINCT hint_profile FROM job_sightings")}
    assert hints == {"varoek"}
    src = conn.execute("SELECT health, last_fetched FROM sources WHERE key='email:jobstreet'").fetchone()
    assert src["health"] == "ok" and src["last_fetched"] == 20


def test_profile_falls_back_to_prefix_then_unknown(cfg, conn):
    out = process_raw(conn, cfg, email_fixture("linkedin_job_alert_synthetic.eml"), folder="INBOX", uid=1)
    assert out["profile"] == "partner"            # from the "W – " alert-name prefix
    out = process_raw(conn, cfg, email_fixture("indeed_alert_real.eml"), folder="INBOX", uid=2)
    assert out["profile"] is None and out["jobs"] == 18


def test_parser_zero_health_flag(cfg, conn):
    out = process_raw(conn, cfg, email_fixture("linkedin_job_alert_broken_synthetic.eml"), folder="partner", uid=3,
                      folder_profile="partner")
    assert out["health_flag"] == "parser_zero" and out["jobs"] == 0
    assert conn.execute("SELECT health FROM sources WHERE key='email:linkedin'").fetchone()["health"] == "parser_zero"
    assert conn.execute("SELECT health_flag FROM emails").fetchone()["health_flag"] == "parser_zero"


def test_non_alert_email_is_recorded_but_not_flagged(cfg, conn):
    out = process_raw(conn, cfg, email_fixture("linkedin_career_insights_real.eml"), folder="varoek", uid=4,
                      folder_profile="varoek")
    assert out["is_alert"] is False and out["jobs"] == 0 and out["health_flag"] is None
    assert conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"] == 0


def test_linkedin_real_job_alert_digest():
    """Real alert (12 Nov 2026): 3 jobs from the main alert + 4 from 'your other alerts'."""
    _, res = parse_email(email_fixture("linkedin_job_alert_real.eml"))
    assert res.parser == "linkedin" and res.is_alert and len(res.jobs) == 7
    j = {x.external_id: x for x in res.jobs}
    first = j["4444989830"]
    assert (first.title, first.company) == ("IT Field Services Support Specialist", "Alvarez & Marsal")
    assert first.location == "Jakarta Metropolitan Area" and first.work_mode == "hybrid"     # shown in the On-site inbox
    assert first.url == "https://www.linkedin.com/jobs/view/4444989830/"
    assert j["4486858259"].company == "Save the Children International" and j["4486858259"].work_mode == "onsite"
    # the work mode only exists in the HTML part
    assert {k for k, v in j.items() if v.work_mode == "remote"} == {"4490045299", "4489067793", "4489029405"}
    assert j["4489029405"].location == "Indonesia" and j["4488249777"].location == "Bangkok Metropolitan Area"
