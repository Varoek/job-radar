"""End-to-end web tests: login, the four inboxes, tracker, employer group page, couple view."""
import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import connect, to_ts
from app.ingest import store_jobs
from app.models import RawJob
from app.rules import evaluate_pending
from app.web.main import create_app

LONG = "Detailed description of the role and the team. " * 8


def _job(ext, title, company, location, profile, mode="onsite", **kw):
    return RawJob(external_id=ext, title=title, company=company, location=location, url=f"https://example.com/{ext}",
                  description=LONG, posted_at=datetime.now(timezone.utc), work_mode=mode, hint_profile=profile, **kw)


@pytest.fixture
def web(cfg, monkeypatch):
    monkeypatch.setenv("JOBRADAR_PASSWORD_VAROEK", "varoek-pass-123")
    monkeypatch.setenv("JOBRADAR_PASSWORD_PARTNER", "partner-pass-123")
    with TestClient(create_app(cfg), follow_redirects=False) as client:
        conn = connect(cfg.db_path)
        store_jobs(conn, cfg, "test", [
            _job("w1", "Contract Manager", "PT Maju Bersama", "Jakarta Selatan, Jakarta Raya", "partner"),
            _job("w2", "Procurement Manager", "PT Acme Energy Jaya Agung", "Jakarta", "partner"),
            _job("w3", "Supply Chain Manager", "Sample Globe Pvt Ltd", "Singapore", "partner"),
            _job("w4", "Contract Manager", "Perth Mining Pty Ltd", "Perth WA", "partner"),
            _job("v1", "IT Support Engineer", "PT Awan", "Jakarta", "varoek"),
            _job("v2", "Cloud Support Engineer", "Remote Co", "Worldwide", "varoek", mode="remote",
                 remote_region="Worldwide"),
        ])
        evaluate_pending(conn, cfg)
        conn.commit()
        conn.close()
        yield client


def login(client, username="varoek", password="varoek-pass-123"):
    r = client.post("/login", data={"username": username, "password": password, "next": "/"})
    assert r.status_code == 303, r.text
    page = client.get(f"/inbox/{username}/onsite")
    assert page.status_code == 200
    token = re.search(r'name="csrf"[^>]*value="([^"]+)"|X-CSRF-Token&quot;:\s*&quot;([^&]+)&quot;|"X-CSRF-Token":\s*"([^"]+)"',
                      page.text)
    assert token, "no CSRF token found in the page"
    return next(g for g in token.groups() if g)


def test_pages_require_login_and_bad_password_is_rejected(web):
    assert web.get("/healthz").text == "ok"
    r = web.get("/tracker")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert web.get("/tracker", headers={"HX-Request": "true"}).status_code == 401
    assert web.post("/login", data={"username": "varoek", "password": "wrong-password"}).status_code == 401


def test_default_view_is_own_profile_and_all_pages_render(web):
    login(web, "partner", "partner-pass-123")
    assert web.get("/").headers["location"].startswith("/inbox/partner/")
    for path in ("/inbox/partner/remote", "/inbox/partner/onsite", "/inbox/varoek/remote", "/inbox/varoek/onsite",
                 "/inbox/partner/onsite?show=dropped", "/inbox/partner/onsite?show=hidden", "/inbox/partner/remote?track=side",
                 "/tracker", "/tracker?view=table", "/tracker/new", "/couple", "/group/employer", "/watchlist", "/sources"):
        r = web.get(path)
        assert r.status_code == 200, f"{path}: {r.status_code}\n{r.text[:400]}"
    assert web.get("/inbox/nobody/remote").status_code == 404


def test_inbox_shows_matches_but_never_group_jobs(web):
    login(web, "partner", "partner-pass-123")
    html = web.get("/inbox/partner/onsite").text
    assert "PT Maju Bersama" in html and "Perth Mining" in html
    assert "acmeenergy" not in html and "Sample Globe" not in html
    assert "PT Awan" in web.get("/inbox/varoek/onsite").text
    assert "Remote Co" in web.get("/inbox/varoek/remote").text


def test_post_without_csrf_is_refused(web):
    login(web)
    assert web.post("/tracker/save", data={"profile_key": "varoek", "title": "X"}).status_code == 403


def test_vote_save_to_tracker_and_stage_moves(web, cfg):
    csrf = login(web)
    conn = connect(cfg.db_path)
    ev = conn.execute("""SELECT e.id FROM evaluations e JOIN jobs j ON j.id=e.job_id
                         WHERE j.company='PT Awan' AND e.profile_key='varoek'""").fetchone()["id"]
    conn.close()
    h = {"X-CSRF-Token": csrf}
    assert web.post(f"/eval/{ev}/vote", data={"vote": 1}, headers=h).status_code == 200
    r = web.post(f"/eval/{ev}/save", headers=h)
    assert r.status_code == 200 and "/tracker/" in r.text
    app_id = int(re.search(r"/tracker/(\d+)", r.text).group(1))
    assert web.post(f"/eval/{ev}/save", headers=h).status_code == 200          # saving twice is harmless
    assert web.post(f"/tracker/{app_id}/stage", data={"stage": "applied", "csrf": csrf}).status_code == 303
    conn = connect(cfg.db_path)
    row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
    assert row["stage"] == "applied" and row["date_applied"] and row["title"] == "IT Support Engineer"
    assert conn.execute("SELECT COUNT(*) c FROM applications").fetchone()["c"] == 1
    assert conn.execute("SELECT COUNT(*) c FROM application_events WHERE application_id=?", (app_id,)).fetchone()["c"] == 2
    assert conn.execute("SELECT vote FROM feedback WHERE evaluation_id=?", (ev,)).fetchone()["vote"] == 1
    conn.close()
    assert "IT Support Engineer" in web.get("/tracker?profile=varoek").text
    assert web.get(f"/eval/{ev}/prompt").status_code == 200


def test_manual_application_add_edit_delete(web, cfg):
    csrf = login(web, "partner", "partner-pass-123")
    data = {"csrf": csrf, "profile_key": "partner", "title": "Procurement Excellence Lead", "company": "Found Elsewhere Ltd",
            "stage": "saved", "follow_up_date": "2026-12-01", "cv_version": "process_excellence", "notes": "via referral"}
    assert web.post("/tracker/save", data=data).status_code == 303
    conn = connect(cfg.db_path)
    row = conn.execute("SELECT * FROM applications").fetchone()
    conn.close()
    assert row["source_label"] == "Manual" and row["follow_up_date"] == "2026-12-01"
    assert web.get(f"/tracker/{row['id']}").status_code == 200
    data.update(app_id=row["id"], stage="interview")
    assert web.post("/tracker/save", data=data).status_code == 303
    assert web.post(f"/tracker/{row['id']}/delete", data={"csrf": csrf}).status_code == 303
    conn = connect(cfg.db_path)
    assert conn.execute("SELECT COUNT(*) c FROM applications").fetchone()["c"] == 0
    conn.close()


def test_employer_group_page_flow(web, cfg):
    csrf = login(web, "partner", "partner-pass-123")
    html = web.get("/group/employer").text
    assert "acmeenergy" in html and "Sample Globe" in html
    conn = connect(cfg.db_path)
    ids = {r["company"]: r["id"] for r in conn.execute(
        "SELECT e.id, j.company FROM evaluations e JOIN jobs j ON j.id=e.job_id WHERE e.status='group'")}
    conn.close()
    acmeenergy, india = ids["PT Acme Energy Jaya Agung"], ids["Sample Globe Pvt Ltd"]
    h = {"X-CSRF-Token": csrf}
    # cannot go to the tracker until Partner says "Can apply"
    assert web.post(f"/eval/{acmeenergy}/save", headers=h).status_code == 400
    assert web.post(f"/eval/{acmeenergy}/group-decision", data={"decision": "can_apply", "csrf": csrf}).status_code == 303
    assert web.post(f"/eval/{acmeenergy}/save", headers=h).status_code == 200
    # still never in the inbox, even after "Can apply"
    assert "acmeenergy" not in web.get("/inbox/partner/onsite").text
    # false match: "Not employer group" whitelists the company and moves the job to the inbox
    assert web.post("/group/employer/not-member", data={"eval_id": india, "csrf": csrf}).status_code == 303
    assert "Sample Globe" in web.get("/inbox/partner/onsite").text
    conn = connect(cfg.db_path)
    assert conn.execute("SELECT status FROM evaluations WHERE id=?", (india,)).fetchone()["status"] == "pass"
    assert conn.execute("SELECT COUNT(*) c FROM company_overrides").fetchone()["c"] == 1
    conn.close()


def test_couple_view_lists_target_cities(web):
    login(web)
    html = web.get("/couple").text
    for city in ("Balikpapan", "Jakarta", "Perth", "Singapore"):
        assert city in html
    assert "market disabled" in html           # Malaysia stays visible but flagged as disabled


def test_logout_ends_the_session(web):
    csrf = login(web)
    assert web.post("/logout", data={"csrf": csrf}).status_code == 303
    assert web.get("/tracker").status_code == 303
