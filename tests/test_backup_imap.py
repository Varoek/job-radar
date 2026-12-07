"""Backup with retention, and the IMAP fetch loop (fake IMAP server; no network)."""
import os
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from app import imap_ingest
from app.backup import prune, run_backup
from app.imap_ingest import fetch_and_process
from app.ingest import store_jobs
from app.models import RawJob

from conftest import email_fixture


# ------------------------------------------------------------------ backup
def test_backup_is_a_complete_readable_copy(cfg, conn):
    store_jobs(conn, cfg, "test", [RawJob(external_id="b1", title="Contract Manager", company="Backup Co",
                                          location="Jakarta", url="https://example.com/b1",
                                          posted_at=datetime.now(timezone.utc), work_mode="onsite")])
    conn.commit()
    out = run_backup(cfg)
    assert out["file"].startswith(str(cfg.data_path / "backups" / "jobradar-")) and out["file"].endswith(".db")
    assert out["bytes"] > 0 and out["removed"] == 0
    copy = sqlite3.connect(out["file"])
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert copy.execute("SELECT company FROM jobs").fetchone()[0] == "Backup Co"
    copy.close()


def test_backup_works_while_the_database_is_open_and_being_written(cfg, conn):
    conn.execute("INSERT INTO kv(key,value) VALUES('uncommitted','1')")       # an open write transaction
    out = run_backup(cfg)
    copy = sqlite3.connect(out["file"])
    assert copy.execute("SELECT COUNT(*) FROM kv WHERE key='uncommitted'").fetchone()[0] == 0   # only committed data
    copy.close()
    conn.rollback()


def test_retention_deletes_only_old_backups(cfg, conn):
    backup_dir = cfg.data_path / "backups"
    backup_dir.mkdir()
    old = backup_dir / "jobradar-20200101-020000.db"
    recent = backup_dir / "jobradar-20991231-020000.db"
    other = backup_dir / "notes.txt"
    for f in (old, recent, other):
        f.write_text("x")
    age = (cfg.backup.retention_days + 1) * 86400
    os.utime(old, (time.time() - age, time.time() - age))
    os.utime(other, (time.time() - age, time.time() - age))
    out = run_backup(cfg)
    assert out["removed"] == 1 and not old.exists()
    assert recent.exists() and other.exists()                  # files that are not backups are never touched
    assert prune(backup_dir, cfg.backup.retention_days) == 0


# -------------------------------------------------------------------- IMAP
class FakeIMAP:
    """Just enough of imaplib.IMAP4_SSL. `boxes` maps folder -> {uid: (labels, raw bytes)}."""
    boxes: dict = {}
    log: list = []
    fail_login = False

    def __init__(self, host, port):
        FakeIMAP.log.append(("connect", host, port))
        self.folder = None

    def login(self, user, password):
        FakeIMAP.log.append(("login", user, password))
        if FakeIMAP.fail_login:
            raise imap_ingest.imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")

    def select(self, name, readonly=False):
        FakeIMAP.log.append(("select", name, readonly))
        self.folder = name.strip('"')
        return ("OK", [b"1"]) if self.folder in FakeIMAP.boxes else ("NO", [b"[NONEXISTENT] Unknown Mailbox"])

    def response(self, code):
        return code, [b"7"]

    def uid(self, command, *args):
        FakeIMAP.log.append((command, self.folder, args[-1]))
        box = FakeIMAP.boxes[self.folder]
        if command == "SEARCH":
            return "OK", [" ".join(str(u) for u in sorted(box)).encode()]
        uid = int(args[0])
        labels, raw = box[uid]
        head = f'1 (X-GM-LABELS ({labels}) UID {uid} BODY[] {{{len(raw)}}}'.encode()
        return "OK", [(head, raw), b")"]

    def logout(self):
        FakeIMAP.log.append(("logout",))


@pytest.fixture
def mail(cfg, monkeypatch):
    FakeIMAP.boxes, FakeIMAP.log, FakeIMAP.fail_login = {"partner": {}, "varoek": {}, "INBOX": {}}, [], False
    monkeypatch.setattr(imap_ingest.imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setenv("GMAIL_USER", "alerts@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    cfg.email.enabled = True
    return FakeIMAP


LINKEDIN, JOBSTREET, INDEED = (email_fixture("linkedin_job_alert_real.eml"),
                               email_fixture("jobstreet_recommendations_real.eml"),
                               email_fixture("indeed_alert_real.eml"))


def hints(conn, source_key):
    return {r[0] for r in conn.execute("SELECT DISTINCT hint_profile FROM job_sightings WHERE source_key=?", (source_key,))}


def test_disabled_or_missing_credentials_do_not_connect(cfg, conn, mail, monkeypatch):
    cfg.email.enabled = False
    assert fetch_and_process(conn, cfg)["emails"] == 0 and mail.log == []
    cfg.email.enabled = True
    monkeypatch.delenv("GMAIL_APP_PASSWORD")
    out = fetch_and_process(conn, cfg)
    assert out["errors"] == ["missing IMAP credentials"] and mail.log == []
    row = conn.execute("SELECT health, last_error FROM sources WHERE key='email:imap'").fetchone()
    assert row["health"] == "error" and "GMAIL_APP_PASSWORD" in row["last_error"]


def test_login_failure_is_reported_on_the_sources_page(cfg, conn, mail):
    mail.fail_login = True
    out = fetch_and_process(conn, cfg)
    assert "AUTHENTICATIONFAILED" in out["errors"][0]
    assert "login failed" in conn.execute("SELECT last_error FROM sources WHERE key='email:imap'").fetchone()[0]


def test_label_folder_decides_the_profile_and_mailbox_is_read_only(cfg, conn, mail):
    mail.boxes["partner"][5] = ("partner", JOBSTREET)
    mail.boxes["varoek"][9] = ("varoek", LINKEDIN)
    out = fetch_and_process(conn, cfg)
    assert out["errors"] == [] and out["emails"] == 2 and out["jobs"] == 27 and out["new"] == 27
    assert hints(conn, "email:jobstreet") == {"partner"} and hints(conn, "email:linkedin") == {"varoek"}
    # app password is used without the spaces Google shows; every folder is opened read-only; nothing is modified
    assert ("login", "alerts@example.com", "abcdefghijklmnop") in mail.log
    selects = [e for e in mail.log if e[0] == "select"]
    assert [s[1] for s in selects] == ['"partner"', '"varoek"', '"INBOX"'] and all(s[2] is True for s in selects)
    assert {e[0] for e in mail.log} == {"connect", "login", "select", "SEARCH", "FETCH", "logout"}
    assert all("PEEK" in e[2] for e in mail.log if e[0] == "FETCH")           # PEEK = does not mark as read
    assert conn.execute("SELECT health FROM sources WHERE key='email:imap'").fetchone()[0] == "ok"
    # the raw email is kept for re-parsing
    raw_path = conn.execute("SELECT raw_path FROM emails WHERE parser='linkedin'").fetchone()[0]
    assert raw_path and os.path.getsize(raw_path) == len(LINKEDIN)


def test_second_run_fetches_only_new_mail(cfg, conn, mail):
    mail.boxes["varoek"][9] = ("varoek", LINKEDIN)
    fetch_and_process(conn, cfg)
    conn.commit()
    first_fetches = sum(1 for e in mail.log if e[0] == "FETCH")
    again = fetch_and_process(conn, cfg)
    assert again["emails"] == 0 and sum(1 for e in mail.log if e[0] == "FETCH") == first_fetches
    assert ("SEARCH", "varoek", "UID 10:*") in mail.log                         # continues after the last UID seen
    mail.boxes["varoek"][12] = ("varoek", INDEED)
    out = fetch_and_process(conn, cfg)
    assert out["emails"] == 1 and out["jobs"] == 18


def test_same_email_in_label_and_inbox_is_processed_once_under_the_label(cfg, conn, mail):
    mail.boxes["partner"][3] = ("partner", JOBSTREET)
    mail.boxes["INBOX"][44] = ("partner", JOBSTREET)          # filter without "Skip the Inbox": Gmail shows it twice
    out = fetch_and_process(conn, cfg)
    assert out["emails"] == 1 and out["jobs"] == 20
    assert conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 1 and hints(conn, "email:jobstreet") == {"partner"}


def test_inbox_mail_uses_gmail_label_then_falls_back_to_both_profiles(cfg, conn, mail):
    mail.boxes["INBOX"][1] = ('"\\\\Inbox" partner', JOBSTREET)       # labelled, but read from INBOX
    mail.boxes["INBOX"][2] = ('"\\\\Inbox"', INDEED)                # no label, no "W -" / "V -" prefix
    fetch_and_process(conn, cfg)
    assert hints(conn, "email:jobstreet") == {"partner"}
    assert hints(conn, "email:indeed") == {None}                    # evaluated for both people


def test_missing_label_does_not_stop_the_other_folders(cfg, conn, mail):
    del mail.boxes["partner"]                                          # label not created / "Show in IMAP" off
    mail.boxes["varoek"][9] = ("varoek", LINKEDIN)
    out = fetch_and_process(conn, cfg)
    assert out["emails"] == 1 and len(out["errors"]) == 1 and "partner" in out["errors"][0]
    row = conn.execute("SELECT health, last_error FROM sources WHERE key='email:imap'").fetchone()
    assert row["health"] == "error" and "cannot open folder/label 'partner'" in row["last_error"]
    assert ("logout",) in mail.log


def test_per_run_limit_then_catches_up(cfg, conn, mail):
    cfg.email.max_messages_per_run = 1
    mail.boxes["varoek"] = {1: ("varoek", LINKEDIN), 2: ("varoek", INDEED)}
    assert fetch_and_process(conn, cfg)["emails"] == 1
    assert fetch_and_process(conn, cfg)["emails"] == 1
    assert conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 2


def test_first_run_only_looks_back_the_configured_days(cfg, conn, mail):
    fetch_and_process(conn, cfg)
    crit = next(e[2] for e in mail.log if e[0] == "SEARCH")
    assert crit.startswith("SINCE ") and len(crit.split()[1].split("-")) == 3     # e.g. SINCE 09-Nov-2026
