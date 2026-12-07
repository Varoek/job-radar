"""Telegram digest, discreet modes and operator alerts. Telegram is a recorded fake; no network."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import telegram
from app.db import kv_set, to_ts, utcnow
from app.digest import collect_items, render, send_alerts, send_digests
from app.imap_ingest import process_raw
from app.ingest import record_run, store_jobs
from app.models import RawJob
from app.rules import evaluate_pending

from conftest import email_fixture

LONG = "Detailed description of the role and the team. " * 8
PARTNER_CHAT, VAROEK_CHAT = "111", "222"


class FakeTelegram:
    def __init__(self, status=200, body='{"ok":true}'):
        self.status, self.body = status, body
        self.sent: list[dict] = []
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.sent.append(json.loads(request.content))
        return httpx.Response(self.status, text=self.body)

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))

    def to(self, chat: str) -> list[dict]:
        return [m for m in self.sent if m["chat_id"] == chat]


@pytest.fixture
def tg(cfg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TESTTOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_PARTNER", PARTNER_CHAT)
    monkeypatch.setenv("TELEGRAM_CHAT_VAROEK", VAROEK_CHAT)
    cfg.app.base_url = "http://192.168.1.107:8090"
    return FakeTelegram()


def _job(ext, title, company, location="Jakarta", profile="partner", mode="onsite", **kw):
    return RawJob(external_id=ext, title=title, company=company, location=location, url=f"https://example.com/{ext}",
                  description=LONG, posted_at=datetime.now(timezone.utc), work_mode=mode, hint_profile=profile, **kw)


def seed(conn, cfg, jobs, scores=None):
    store_jobs(conn, cfg, "test", jobs)
    evaluate_pending(conn, cfg)
    for company, score in (scores or {}).items():
        conn.execute("""UPDATE evaluations SET final_score=?, reason='Good fit for the role.' WHERE job_id IN
                        (SELECT id FROM jobs WHERE company=?)""", (score, company))
    conn.commit()


def partner_jobs():
    career = [_job(f"c{i}", "Contract Manager", f"Career Co {i}") for i in range(1, 8)]              # 7 career matches
    side = [_job(f"s{i}", "Freelance Content Writer", f"Side Co {i}", location="Worldwide", mode="remote",
                 remote_region="Worldwide") for i in range(1, 6)]                                     # 5 side gigs
    return career + side


def followup(conn, profile, title, days_from_today, stage="applied", cfg=None):
    day = (datetime.now(cfg.tz) + timedelta(days=days_from_today)).strftime("%Y-%m-%d")
    conn.execute("""INSERT INTO applications(profile_key,track,title,company,stage,follow_up_date,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?)""", (profile, "career", title, "Tracker Co", stage, day, utcnow(), utcnow()))
    conn.commit()


# ---------------------------------------------------------------- content
def test_digest_takes_top_5_career_and_top_3_side_by_score(cfg, conn, tg):
    scores = {f"Career Co {i}": 60 + i for i in range(1, 8)} | {f"Side Co {i}": 70 + i for i in range(1, 6)}
    seed(conn, cfg, partner_jobs(), scores)
    items = collect_items(conn, cfg, "partner")
    assert [r["company"] for r in items["career"]] == [f"Career Co {i}" for i in (7, 6, 5, 4, 3)]
    assert [r["company"] for r in items["side"]] == [f"Side Co {i}" for i in (5, 4, 3)]


def test_each_item_has_title_company_place_score_reason_and_link(cfg, conn, tg):
    cfg.profiles["partner"].discreet = "off"
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 82})
    text = render(cfg, "partner", collect_items(conn, cfg, "partner"))
    assert "Contract Manager - Career Co 1 - Jakarta" in text and "<b>82</b>" in text
    assert "Good fit for the role." in text and 'href="https://example.com/c1"' in text
    assert 'href="http://192.168.1.107:8090"' in text


def test_low_scores_old_jobs_hidden_and_group_jobs_are_left_out(cfg, conn, tg):
    seed(conn, cfg, [
        _job("c1", "Contract Manager", "Good Co"),
        _job("c2", "Contract Manager", "Low Co"),
        _job("c3", "Contract Manager", "Old Co"),
        _job("c4", "Contract Manager", "Hidden Co"),
        _job("c5", "Procurement Manager", "PT Acme Energy Jaya Agung"),          # employer group: never in a digest
    ], {"Good Co": 80, "Low Co": cfg.digest.min_score - 1, "Old Co": 90, "Hidden Co": 90, "PT Acme Energy Jaya Agung": 95})
    old = to_ts(datetime.now(timezone.utc) - timedelta(days=cfg.digest.max_age_days + 1))
    conn.execute("UPDATE jobs SET first_seen_at=? WHERE company='Old Co'", (old,))
    conn.execute("UPDATE evaluations SET user_hidden=1 WHERE job_id IN (SELECT id FROM jobs WHERE company='Hidden Co')")
    conn.commit()
    send_digests(conn, cfg, client=tg.client)
    text = tg.to(PARTNER_CHAT)[0]["text"]
    assert "Good Co" in text
    for absent in ("Low Co", "Old Co", "Hidden Co", "acmeenergy"):
        assert absent not in text


def test_followups_due_today_and_overdue_are_listed(cfg, conn, tg):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 80})
    followup(conn, "partner", "Due Today Role", 0, cfg=cfg)
    followup(conn, "partner", "Overdue Role", -3, cfg=cfg)
    followup(conn, "partner", "Future Role", 5, cfg=cfg)
    followup(conn, "partner", "Closed Role", -1, stage="rejected", cfg=cfg)
    followup(conn, "varoek", "His Role", 0, cfg=cfg)
    send_digests(conn, cfg, client=tg.client)
    text = tg.to(PARTNER_CHAT)[0]["text"]
    assert "Follow-ups due" in text and "Due Today Role" in text and "Overdue Role" in text
    assert "Future Role" not in text and "Closed Role" not in text and "His Role" not in text
    assert "1 new match, 2 follow-ups due" in text
    assert "His Role" in tg.to(VAROEK_CHAT)[0]["text"]            # each person gets only their own


# --------------------------------------------------------------- delivery
def test_separate_private_chats_and_bot_token_in_url(cfg, conn, tg):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1"),
                     _job("v1", "IT Support Engineer", "Infra Co", profile="varoek")],
         {"Career Co 1": 80, "Infra Co": 75})
    out = send_digests(conn, cfg, client=tg.client)
    assert out == {"partner": "sent 1 jobs, 0 follow-ups", "varoek": "sent 1 jobs, 0 follow-ups"}
    assert len(tg.sent) == 2 and all(u == "https://api.telegram.org/bot123:TESTTOKEN/sendMessage" for u in tg.urls)
    w, v = tg.to(PARTNER_CHAT)[0], tg.to(VAROEK_CHAT)[0]
    assert "Career Co 1" in w["text"] and "Infra Co" not in w["text"]
    assert "Infra Co" in v["text"] and "Career Co 1" not in v["text"]
    assert w["parse_mode"] == "HTML" and w["disable_web_page_preview"] is True


def test_a_job_is_sent_once_and_not_twice_the_same_day(cfg, conn, tg):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 80})
    send_digests(conn, cfg, client=tg.client)
    assert send_digests(conn, cfg, client=tg.client)["partner"] == "skipped: already sent today"
    # next day (forced here): the same job is not repeated
    assert send_digests(conn, cfg, force=True, client=tg.client)["partner"] in ("weekly nothing-new note sent",
                                                                               "nothing new: no message")
    assert sum("Career Co 1" in m["text"] for m in tg.sent) == 1


def test_failed_send_is_recorded_and_jobs_are_retried_next_time(cfg, conn, tg):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 80})
    broken = FakeTelegram(status=403, body='{"ok":false,"description":"Forbidden: bot was blocked by the user"}')
    out = send_digests(conn, cfg, client=broken.client)
    assert out["partner"].startswith("error: HTTP 403") and "blocked" in out["partner"]
    row = conn.execute("SELECT ok, error FROM digests WHERE profile_key='partner'").fetchone()
    assert row["ok"] == 0 and "403" in row["error"]
    assert send_digests(conn, cfg, client=tg.client)["partner"] == "sent 1 jobs, 0 follow-ups"     # nothing was lost


def test_missing_chat_id_or_token_never_raises(cfg, conn, tg, monkeypatch):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 80})
    monkeypatch.delenv("TELEGRAM_CHAT_PARTNER")
    assert send_digests(conn, cfg, client=tg.client)["partner"] == "skipped: chat id not set"
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert telegram.send(VAROEK_CHAT, "x", client=tg.client) == (False, "TELEGRAM_BOT_TOKEN or chat id not set")


def test_network_failure_is_reported_not_raised(tg):
    def boom(request):
        raise httpx.ConnectError("no internet")
    ok, err = telegram.send(PARTNER_CHAT, "hello", client=httpx.Client(transport=httpx.MockTransport(boom)))
    assert ok is False and "ConnectError" in err


def test_long_messages_are_split_on_line_boundaries(tg):
    text = "\n".join(f"<b>line {i}</b> " + "x" * 80 for i in range(120))          # ~11,000 characters
    ok, _ = telegram.send(PARTNER_CHAT, text, client=tg.client)
    assert ok and len(tg.sent) >= 3
    assert all(len(m["text"]) <= telegram.LIMIT for m in tg.sent)
    assert "\n".join(m["text"] for m in tg.sent) == text                          # nothing lost, no tag cut in half
    assert all(m["text"].count("<b>") == m["text"].count("</b>") for m in tg.sent)


# ---------------------------------------------------------- nothing new
def test_nothing_new_sends_no_message_except_one_weekly_note(cfg, conn, tg):
    today = datetime.now(cfg.tz).weekday()
    cfg.schedule.weekly_note_weekday = (today + 1) % 7                # not today
    out = send_digests(conn, cfg, client=tg.client)
    assert out == {"partner": "nothing new: no message", "varoek": "nothing new: no message"} and tg.sent == []

    cfg.schedule.weekly_note_weekday = today                          # today is the weekly-note day
    out = send_digests(conn, cfg, client=tg.client)
    assert out["partner"] == "weekly nothing-new note sent" and len(tg.sent) == 2
    assert tg.to(PARTNER_CHAT)[0]["text"] == "Job Radar: nothing new this week."
    # running again (e.g. after a restart) does not repeat the note
    send_digests(conn, cfg, client=tg.client)
    assert len(tg.sent) == 2


def test_no_weekly_note_in_a_week_that_had_a_digest(cfg, conn, tg):
    cfg.schedule.weekly_note_weekday = datetime.now(cfg.tz).weekday()
    three_days_ago = to_ts(datetime.now(timezone.utc) - timedelta(days=3))
    conn.execute("INSERT INTO digests(profile_key,sent_at,kind,item_count,ok) VALUES('partner',?,'daily',4,1)",
                 (three_days_ago,))
    conn.commit()
    assert send_digests(conn, cfg, client=tg.client)["partner"] == "nothing new: no message"
    assert tg.to(PARTNER_CHAT) == []


# ------------------------------------------------------- discreet modes
def test_partner_default_is_silent_with_a_neutral_first_line_and_spoilers(cfg, conn, tg):
    assert cfg.profiles["partner"].discreet == "spoiler" and cfg.profiles["varoek"].discreet == "off"
    seed(conn, cfg, partner_jobs() + [_job("v1", "IT Support Engineer", "Infra Co", profile="varoek")],
         {f"Career Co {i}": 80 for i in range(1, 8)} | {f"Side Co {i}": 70 for i in range(1, 6)} | {"Infra Co": 75})
    followup(conn, "partner", "Secret Follow Up", 0, cfg=cfg)
    send_digests(conn, cfg, client=tg.client)
    w, v = tg.to(PARTNER_CHAT)[0], tg.to(VAROEK_CHAT)[0]
    assert w["disable_notification"] is True and v["disable_notification"] is False
    lines = w["text"].split("\n")
    # the notification preview is the start of the message: only a count, no title, no company
    assert lines[0] == "Your daily update: 8 new matches, 1 follow-up due."
    # every title, company, reason and follow-up is wrapped so it stays hidden until tapped
    for line in lines[1:]:
        for secret in ("Contract Manager", "Career Co", "Content Writer", "Side Co", "Good fit", "Secret Follow Up",
                       "Tracker Co"):
            if secret in line:
                start, end = line.index("<tg-spoiler>"), line.index("</tg-spoiler>")
                assert start < line.index(secret) < end, line
    assert w["text"].count("<tg-spoiler>") == w["text"].count("</tg-spoiler>") >= 17      # 8 jobs + 8 reasons + 1 follow-up
    # Varoek's is a normal message
    assert "tg-spoiler" not in v["text"] and v["text"].startswith("<b>Job Radar - ")


def test_summary_only_mode_sends_just_the_count_and_a_link(cfg, conn, tg):
    cfg.profiles["partner"].discreet = "summary_only"
    seed(conn, cfg, partner_jobs(), {f"Career Co {i}": 80 for i in range(1, 8)})
    send_digests(conn, cfg, client=tg.client)
    w = tg.to(PARTNER_CHAT)[0]
    assert w["text"] == 'Your daily update: 8 new matches.\n<a href="http://192.168.1.107:8090">Open Job Radar</a>'
    assert w["disable_notification"] is True
    # the jobs still count as delivered, so tomorrow's count is not inflated
    assert conn.execute("SELECT COUNT(*) c FROM evaluations WHERE digested_at IS NOT NULL").fetchone()["c"] == 8


def test_singular_wording(cfg, conn, tg):
    seed(conn, cfg, [_job("c1", "Contract Manager", "Career Co 1")], {"Career Co 1": 80})
    send_digests(conn, cfg, client=tg.client)
    assert tg.to(PARTNER_CHAT)[0]["text"].startswith("Your daily update: 1 new match.")


def test_html_in_job_text_is_escaped(cfg, conn, tg):
    cfg.profiles["partner"].discreet = "off"
    seed(conn, cfg, [_job("c1", "Contract Manager <R&D>", "A&B <Holdings>")], {"A&B <Holdings>": 80})
    text = render(cfg, "partner", collect_items(conn, cfg, "partner"))
    assert "Contract Manager &lt;R&amp;D&gt; - A&amp;B &lt;Holdings&gt;" in text and "<R&D>" not in text


# ------------------------------------------------------------- alerts
def fail_source(conn, key="remotive", times=2, error="HTTP 500 from feed"):
    for _ in range(times):
        record_run(conn, key, "api", "Remotive", utcnow(), 0, 0, error)
    conn.commit()


def test_source_alert_after_two_failures_goes_to_operator_once(cfg, conn, tg):
    fail_source(conn, times=1)
    assert send_alerts(conn, cfg, client=tg.client) == [] and tg.sent == []          # one failure is not an incident
    fail_source(conn, times=1)
    msgs = send_alerts(conn, cfg, client=tg.client)
    assert len(msgs) == 1 and len(tg.sent) == 1
    alert = tg.sent[0]
    assert alert["chat_id"] == VAROEK_CHAT and alert["disable_notification"] is False     # the operator, with sound
    assert "Job Radar alert" in alert["text"] and "Remotive" in alert["text"] and "HTTP 500" in alert["text"]
    assert send_alerts(conn, cfg, client=tg.client) == [] and len(tg.sent) == 1           # same incident: no repeat
    assert tg.to(PARTNER_CHAT) == []
    assert conn.execute("SELECT kind, ok FROM digests").fetchone()["kind"] == "alert"


def test_alert_repeats_after_recovery_or_when_the_error_changes(cfg, conn, tg):
    fail_source(conn)
    send_alerts(conn, cfg, client=tg.client)
    fail_source(conn, times=1, error="timeout")                                # a different error
    assert len(send_alerts(conn, cfg, client=tg.client)) == 1
    record_run(conn, "remotive", "api", "Remotive", utcnow(), 12, 3, None)     # recovers
    assert send_alerts(conn, cfg, client=tg.client) == []
    fail_source(conn, error="timeout")                                         # breaks again, same error as before
    assert len(send_alerts(conn, cfg, client=tg.client)) == 1
    assert len(tg.sent) == 3


def test_parser_that_extracts_nothing_raises_an_alert(cfg, conn, tg):
    out = process_raw(conn, cfg, email_fixture("linkedin_job_alert_broken_synthetic.eml"), folder="varoek",
                      folder_profile="varoek")
    conn.commit()
    assert out["health_flag"] == "parser_zero"
    msgs = send_alerts(conn, cfg, client=tg.client)
    assert len(msgs) == 1 and "Parser problem" in msgs[0] and "LinkedIn" in msgs[0]
    assert "layout probably changed" in tg.to(VAROEK_CHAT)[0]["text"]


def test_ai_cap_alert_once_per_day(cfg, conn, tg):
    kv_set(conn, "ai:capped_on", datetime.now(cfg.tz).strftime("%Y-%m-%d"))
    msgs = send_alerts(conn, cfg, client=tg.client)
    assert len(msgs) == 1 and f"daily cap of {cfg.ai.daily_cap_calls} calls" in msgs[0]
    assert send_alerts(conn, cfg, client=tg.client) == []
    kv_set(conn, "ai:capped_on", "2020-01-01")                                 # a cap from another day is not news
    conn.execute("DELETE FROM kv WHERE key='alerted:ai_cap'")
    assert send_alerts(conn, cfg, client=tg.client) == []


def test_ai_setup_error_alert_once_and_again_if_it_changes(cfg, conn, tg):
    kv_set(conn, "ai:config_error", {"at": utcnow(), "error": "HTTP 401: API key rejected"})
    assert "API key rejected" in send_alerts(conn, cfg, client=tg.client)[0]
    assert send_alerts(conn, cfg, client=tg.client) == []
    kv_set(conn, "ai:config_error", {"at": utcnow(), "error": "HTTP 404: model not found - check ai.model"})
    assert "model not found" in send_alerts(conn, cfg, client=tg.client)[0]
    conn.execute("DELETE FROM kv WHERE key='ai:config_error'")                 # fixed
    assert send_alerts(conn, cfg, client=tg.client) == []
    kv_set(conn, "ai:config_error", {"at": utcnow(), "error": "HTTP 401: API key rejected"})
    assert len(send_alerts(conn, cfg, client=tg.client)) == 1                  # the same mistake later is reported again


def test_several_problems_go_out_as_one_message(cfg, conn, tg):
    fail_source(conn)
    fail_source(conn, key="jobicy", error="HTTP 429")
    kv_set(conn, "ai:capped_on", datetime.now(cfg.tz).strftime("%Y-%m-%d"))
    assert len(send_alerts(conn, cfg, client=tg.client)) == 3 and len(tg.sent) == 1
    assert tg.sent[0]["text"].count("\n- ") == 3


def test_alert_is_not_lost_when_telegram_is_down_or_not_set_up(cfg, conn, tg, monkeypatch):
    fail_source(conn)
    down = FakeTelegram(status=502, body="bad gateway")
    assert len(send_alerts(conn, cfg, client=down.client)) == 1                # tried, Telegram refused
    monkeypatch.delenv("TELEGRAM_CHAT_VAROEK")
    assert len(send_alerts(conn, cfg, client=tg.client)) == 1 and tg.sent == []          # not configured yet
    monkeypatch.setenv("TELEGRAM_CHAT_VAROEK", VAROEK_CHAT)
    assert len(send_alerts(conn, cfg, client=tg.client)) == 1 and len(tg.sent) == 1      # delivered once it works
    assert send_alerts(conn, cfg, client=tg.client) == []
    assert [r["ok"] for r in conn.execute("SELECT ok FROM digests ORDER BY id")] == [0, 0, 1]


def test_unknown_alert_profile_disables_alerts(cfg, conn, tg):
    cfg.digest.alerts_profile = "nobody"
    fail_source(conn)
    assert send_alerts(conn, cfg, client=tg.client) == [] and tg.sent == []
