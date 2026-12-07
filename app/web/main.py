"""FastAPI + Jinja2 + HTMX web UI."""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..config import Config, get_config
from ..db import connect, init_db, jload, kv_get, kv_set, parse_ts, to_ts, utcnow
from ..grader import api_key, calls_today, cost_this_month
from ..pipeline import bootstrap, run_in_background
from ..rules import evaluate_pending
from ..security import COOKIE, current_user, ensure_users, login as do_login, logout as do_logout
from ..textutil import company_norm

log = logging.getLogger("jobradar")
HERE = Path(__file__).parent
STAGES = [("saved", "Saved"), ("applied", "Applied"), ("screening", "Screening"), ("interview", "Interview"),
          ("offer", "Offer"), ("rejected", "Rejected"), ("withdrawn", "Withdrawn"), ("no_response", "No response")]
STAGE_KEYS = [s[0] for s in STAGES]
PAGE_SIZE = 50


class NotLoggedIn(Exception):
    pass


def create_app(cfg: Optional[Config] = None) -> FastAPI:
    cfg = cfg or get_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(cfg.db_path)
        bootstrap(cfg)
        conn = connect(cfg.db_path)
        try:
            created = ensure_users(conn, cfg)
            conn.commit()
            if created:
                log.info("created users from .env passwords: %s", created)
        finally:
            conn.close()
        sched = None
        if cfg.schedule.enabled and not os.environ.get("JOBRADAR_NO_SCHEDULER"):
            from ..scheduler import start_scheduler
            sched = start_scheduler(cfg)
        yield
        if sched:
            sched.shutdown(wait=False)

    app = FastAPI(title="Job Radar", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))

    # ---- template helpers ---------------------------------------------
    def fmt_dt(value: Optional[str], fmt: str = "%d %b %H:%M") -> str:
        dt = parse_ts(value)
        return dt.astimezone(cfg.tz).strftime(fmt) if dt else ""

    def age(value: Optional[str]) -> str:
        dt = parse_ts(value)
        if not dt:
            return ""
        hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        if hours < 1:
            return "just now"
        if hours < 24:
            return f"{int(hours)}h ago"
        return f"{int(hours // 24)}d ago"

    def money(row) -> str:
        if row["salary_min"] is None:
            return row["salary_text"] or ""
        lo, hi = row["salary_min"], row["salary_max"] or row["salary_min"]
        rng = f"{lo:,.0f}" if lo == hi else f"{lo:,.0f} - {hi:,.0f}"
        return f"{row['currency'] or ''} {rng} / {row['period'] or 'period'}"

    templates.env.filters.update(dt=fmt_dt, age=age, jlist=lambda v: jload(v))
    templates.env.globals.update(money=money, STAGES=STAGES, version=__version__)

    # ---- dependencies -------------------------------------------------
    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = connect(cfg.db_path)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def require_user(request: Request, conn: sqlite3.Connection = Depends(get_conn),
                     csrf: str = Form(default="")) -> sqlite3.Row:
        user = current_user(conn, request.cookies.get(COOKIE))
        if not user:
            raise NotLoggedIn()
        if request.method == "POST":
            sent = request.headers.get("X-CSRF-Token") or csrf
            if sent != user["csrf"]:
                raise HTTPException(status_code=403, detail="CSRF token missing or wrong. Reload the page.")
        return user

    @app.exception_handler(NotLoggedIn)
    async def _not_logged_in(request: Request, exc: NotLoggedIn):
        if request.headers.get("HX-Request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse(f"/login?next={quote(request.url.path)}", status_code=303)

    def page(request: Request, conn: sqlite3.Connection, user: sqlite3.Row, name: str, **ctx) -> HTMLResponse:
        base = {
            "user": user, "cfg": cfg, "csrf": user["csrf"], "ai_used": calls_today(conn, cfg),
            "ai_cap": cfg.ai.daily_cap_calls, "ai_on": bool(cfg.ai.enabled and api_key(cfg)),
            "path": request.url.path,
        }
        base.update(ctx)
        return templates.TemplateResponse(request, name, base)

    def eval_or_404(conn: sqlite3.Connection, eval_id: int) -> sqlite3.Row:
        row = conn.execute(
            """SELECT e.*, j.title, j.company, j.company_norm, j.location_raw, j.city, j.country, j.url,
                      j.description, j.salary_text, j.thin_data, j.work_mode
               FROM evaluations e JOIN jobs j ON j.id=e.job_id WHERE e.id=?""", (eval_id,)).fetchone()
        if not row:
            raise HTTPException(404, "evaluation not found")
        return row

    # ---- auth ---------------------------------------------------------
    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok"

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/", error: str = ""):
        return templates.TemplateResponse(request, "login.html", {"next": next, "error": error, "cfg": cfg})

    @app.post("/login")
    def login_submit(request: Request, username: str = Form(...), password: str = Form(...), next: str = Form("/"),
                     conn: sqlite3.Connection = Depends(get_conn)):
        token = do_login(conn, cfg, username, password)
        if not token:
            return templates.TemplateResponse(request, "login.html",
                                              {"next": next, "error": "Wrong username or password.", "cfg": cfg},
                                              status_code=401)
        target = next if next.startswith("/") and not next.startswith("//") else "/"
        resp = RedirectResponse(target, status_code=303)
        resp.set_cookie(COOKIE, token, max_age=cfg.app.session_days * 86400, httponly=True, samesite="lax",
                        secure=cfg.app.base_url.startswith("https://"))
        return resp

    @app.post("/logout")
    def logout(request: Request, user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        do_logout(conn, request.cookies.get(COOKIE))
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/")
    def home(user=Depends(require_user)):
        return RedirectResponse(f"/inbox/{user['profile_key']}/remote", status_code=303)

    # ---- inbox --------------------------------------------------------
    @app.get("/inbox/{profile_key}/{mode}", response_class=HTMLResponse)
    def inbox(request: Request, profile_key: str, mode: str, track: str = "", sort: str = "score",
              country: str = "", city: str = "", source: str = "", show: str = "active", page_no: int = 1,
              user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        if profile_key not in cfg.profiles or mode not in ("remote", "onsite"):
            raise HTTPException(404, "unknown inbox")
        profile = cfg.profiles[profile_key]
        tracks = [(k, t) for k, t in profile.tracks.items() if mode in t.modes]
        if not tracks:
            raise HTTPException(404, "no track for this inbox")
        if track not in dict(tracks):
            track = tracks[0][0]
        where = ["e.profile_key=?", "e.inbox=?", "e.track=?"]
        params: list = [profile_key, mode, track]
        min_score = cfg.scoring.inbox_min_score
        if show == "hidden":
            where.append("e.status='pass' AND (e.hidden=1 OR e.user_hidden=1 OR e.final_score<?)")
            params.append(min_score)
        elif show == "dropped":
            where.append("e.status='drop'")
        else:
            show = "active"
            where.append("e.status='pass' AND e.hidden=0 AND e.user_hidden=0 AND e.final_score>=?")
            params.append(min_score)
        base_where, base_params = " AND ".join(where), list(params)
        if country:
            where.append("j.country=?")
            params.append(country)
        if city:
            where.append("j.city=?")
            params.append(city)
        if source:
            where.append("EXISTS(SELECT 1 FROM job_sightings s WHERE s.job_id=j.id AND s.source_key=?)")
            params.append(source)
        order = "COALESCE(j.posted_at, j.first_seen_at) DESC" if sort == "date" else \
            "e.final_score DESC, COALESCE(j.posted_at, j.first_seen_at) DESC"
        sql_where = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) c FROM evaluations e JOIN jobs j ON j.id=e.job_id WHERE {sql_where}",
                             params).fetchone()["c"]
        rows = conn.execute(
            f"""SELECT e.*, j.title, j.company, j.location_raw, j.city, j.country, j.work_mode, j.url, j.posted_at,
                       j.first_seen_at, j.salary_text, j.salary_min, j.salary_max, j.currency, j.period, j.thin_data,
                       j.remote_region,
                       (SELECT GROUP_CONCAT(DISTINCT s.source_key) FROM job_sightings s WHERE s.job_id=j.id) AS sources,
                       (SELECT vote FROM feedback f WHERE f.evaluation_id=e.id AND f.user_id=?) AS my_vote,
                       (SELECT a.id FROM applications a WHERE a.job_id=j.id AND a.profile_key=e.profile_key LIMIT 1) AS app_id
                FROM evaluations e JOIN jobs j ON j.id=e.job_id
                WHERE {sql_where} ORDER BY {order} LIMIT ? OFFSET ?""",
            [user["id"], *params, PAGE_SIZE, (max(page_no, 1) - 1) * PAGE_SIZE]).fetchall()

        def options(expr: str) -> list[str]:
            q = f"SELECT DISTINCT {expr} v FROM evaluations e JOIN jobs j ON j.id=e.job_id WHERE {base_where} ORDER BY 1"
            return [r["v"] for r in conn.execute(q, base_params) if r["v"]]

        src_rows = conn.execute(
            f"""SELECT DISTINCT s.source_key v FROM job_sightings s JOIN evaluations e ON e.job_id=s.job_id
                JOIN jobs j ON j.id=e.job_id WHERE {base_where} ORDER BY 1""", base_params).fetchall()
        counts = {r["k"]: r["c"] for r in conn.execute(
            """SELECT e.track k, COUNT(*) c FROM evaluations e WHERE e.profile_key=? AND e.inbox=? AND e.status='pass'
               AND e.hidden=0 AND e.user_hidden=0 AND e.final_score>=? GROUP BY e.track""",
            (profile_key, mode, min_score))}
        return page(request, conn, user, "inbox.html", profile_key=profile_key, profile=profile, mode=mode,
                    tracks=tracks, track=track, rows=rows, total=total, sort=sort, country=country, city=city,
                    source=source, show=show, page_no=max(page_no, 1), page_size=PAGE_SIZE, counts=counts,
                    countries=options("j.country"), cities=options("j.city"), sources=[r["v"] for r in src_rows])

    @app.post("/eval/{eval_id}/vote", response_class=HTMLResponse)
    def vote(request: Request, eval_id: int, vote: int = Form(...), user=Depends(require_user),
             conn: sqlite3.Connection = Depends(get_conn)):
        eval_or_404(conn, eval_id)
        vote = 1 if vote > 0 else -1
        current = conn.execute("SELECT vote FROM feedback WHERE evaluation_id=? AND user_id=?",
                               (eval_id, user["id"])).fetchone()
        if current and current["vote"] == vote:
            conn.execute("DELETE FROM feedback WHERE evaluation_id=? AND user_id=?", (eval_id, user["id"]))
            vote = 0
        else:
            conn.execute(
                """INSERT INTO feedback(evaluation_id,user_id,vote,created_at) VALUES(?,?,?,?)
                   ON CONFLICT(evaluation_id,user_id) DO UPDATE SET vote=excluded.vote, created_at=excluded.created_at""",
                (eval_id, user["id"], vote, utcnow()))
        return templates.TemplateResponse(request, "_votes.html", {"eval_id": eval_id, "my_vote": vote})

    @app.post("/eval/{eval_id}/hide", response_class=HTMLResponse)
    def hide(eval_id: int, undo: int = Form(0), user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        eval_or_404(conn, eval_id)
        conn.execute("UPDATE evaluations SET user_hidden=? WHERE id=?", (0 if undo else 1, eval_id))
        return HTMLResponse("")

    def _create_application(conn: sqlite3.Connection, ev: sqlite3.Row, user: sqlite3.Row) -> int:
        existing = conn.execute("SELECT id FROM applications WHERE job_id=? AND profile_key=?",
                                (ev["job_id"], ev["profile_key"])).fetchone()
        if existing:
            return existing["id"]
        now = utcnow()
        cur = conn.execute(
            """INSERT INTO applications(job_id,profile_key,track,title,company,location,url,stage,cv_version,
                   salary_posted,source_label,created_by,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ev["job_id"], ev["profile_key"], ev["track"], ev["title"], ev["company"],
             ev["city"] or ev["location_raw"] or ("Remote" if ev["inbox"] == "remote" else ""), ev["url"], "saved",
             ev["best_cv_version"], ev["salary_text"], "Job Radar inbox", user["id"], now, now))
        conn.execute("INSERT INTO application_events(application_id,from_stage,to_stage,at,user_id) VALUES(?,?,?,?,?)",
                     (cur.lastrowid, None, "saved", now, user["id"]))
        return cur.lastrowid

    @app.post("/eval/{eval_id}/save", response_class=HTMLResponse)
    def save_to_tracker(eval_id: int, user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        ev = eval_or_404(conn, eval_id)
        if ev["status"] == "group" and ev["group_decision"] != "can_apply":
            raise HTTPException(400, "mark this job 'Can apply' first")
        app_id = _create_application(conn, ev, user)
        return HTMLResponse(f'<a class="chip ok" id="save-{eval_id}" href="/tracker/{app_id}">In tracker &#10003;</a>')

    @app.get("/eval/{eval_id}/prompt", response_class=HTMLResponse)
    def tailoring_prompt(request: Request, eval_id: int, cv: str = "", user=Depends(require_user),
                         conn: sqlite3.Connection = Depends(get_conn)):
        ev = eval_or_404(conn, eval_id)
        profile = cfg.profiles[ev["profile_key"]]
        keys = [c.key for c in profile.cv_versions]
        cv_key = cv if cv in keys else (ev["best_cv_version"] if ev["best_cv_version"] in keys else (keys[0] if keys else ""))
        cv_label = next((c.label for c in profile.cv_versions if c.key == cv_key), "")
        cv_text = cfg.cv_text(ev["profile_key"], cv_key) if cv_key else "[No CV versions configured in config.yaml]"
        description = (ev["description"] or "").strip()
        if ev["thin_data"] or len(description) < 200:
            description = (description + "\n\n" if description else "") + \
                "[Job Radar only has the short alert text for this job. PASTE THE FULL JOB POST HERE before sending.]"
        prompt = f"""You are helping me tailor my CV for one specific job. Work only from the CV below: do not invent employers, dates, numbers, tools or skills. If something the job asks for is missing from my CV, list it as a gap instead of adding it.

## What I need
1. Fit check: 5 bullets on where I match and where I do not, and a blunt verdict (apply / apply with caveats / skip).
2. Tailored CV: a rewritten professional summary (3-4 lines) and my experience bullets reordered and reworded for this job, keeping every fact true.
3. Keywords from the job post that are missing from my CV, and where I could honestly add them.
4. A short cover note (120-150 words) I can paste into the application form.
5. Three questions I should be ready for in an interview for this role.
Write in the language of the job post.

## Job post
Title: {ev['title']}
Company: {ev['company'] or 'not stated'}
Location: {ev['location_raw'] or ('Remote' if ev['inbox'] == 'remote' else 'not stated')}
Salary: {ev['salary_text'] or 'not stated'}
Link: {ev['url'] or 'n/a'}

{description}

## My CV (version: {cv_label or cv_key or 'n/a'})
{cv_text}
"""
        return page(request, conn, user, "prompt.html", ev=ev, prompt=prompt, cv_key=cv_key, profile=profile)

    # ---- tracker ------------------------------------------------------
    @app.get("/tracker", response_class=HTMLResponse)
    def tracker(request: Request, profile: str = "", view: str = "board", user=Depends(require_user),
                conn: sqlite3.Connection = Depends(get_conn)):
        profile = profile if profile in cfg.profiles else user["profile_key"]
        apps = conn.execute("SELECT * FROM applications WHERE profile_key=? ORDER BY updated_at DESC", (profile,)).fetchall()
        today = datetime.now(cfg.tz).strftime("%Y-%m-%d")
        by_stage = {k: [a for a in apps if a["stage"] == k] for k in STAGE_KEYS}
        return page(request, conn, user, "tracker.html", apps=apps, by_stage=by_stage, profile_key=profile,
                    view=view if view in ("board", "table") else "board", today=today)

    def _form_ctx(profile_key: str) -> dict:
        return {"cv_versions": cfg.profiles[profile_key].cv_versions, "profiles": cfg.profiles}

    @app.get("/tracker/new", response_class=HTMLResponse)
    def tracker_new(request: Request, profile: str = "", user=Depends(require_user),
                    conn: sqlite3.Connection = Depends(get_conn)):
        profile = profile if profile in cfg.profiles else user["profile_key"]
        return page(request, conn, user, "tracker_form.html", app=None, profile_key=profile, events=[],
                    **_form_ctx(profile))

    @app.get("/tracker/{app_id}", response_class=HTMLResponse)
    def tracker_edit(request: Request, app_id: int, user=Depends(require_user),
                     conn: sqlite3.Connection = Depends(get_conn)):
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "application not found")
        events = conn.execute("SELECT * FROM application_events WHERE application_id=? ORDER BY at", (app_id,)).fetchall()
        return page(request, conn, user, "tracker_form.html", app=row, profile_key=row["profile_key"], events=events,
                    **_form_ctx(row["profile_key"]))

    @app.post("/tracker/save")
    def tracker_save(app_id: int = Form(0), profile_key: str = Form(...), title: str = Form(...),
                     company: str = Form(""), location: str = Form(""), url: str = Form(""), stage: str = Form("saved"),
                     track: str = Form("career"), date_applied: str = Form(""), follow_up_date: str = Form(""),
                     cv_version: str = Form(""), contact_person: str = Form(""), salary_posted: str = Form(""),
                     notes: str = Form(""), user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        if profile_key not in cfg.profiles or stage not in STAGE_KEYS or not title.strip():
            raise HTTPException(400, "invalid application data")
        now = utcnow()
        values = (profile_key, track, title.strip(), company.strip(), location.strip(), url.strip(), stage,
                  date_applied or None, follow_up_date or None, cv_version or None, contact_person.strip(),
                  salary_posted.strip(), notes.strip())
        if app_id:
            old = conn.execute("SELECT stage FROM applications WHERE id=?", (app_id,)).fetchone()
            if not old:
                raise HTTPException(404, "application not found")
            conn.execute(
                """UPDATE applications SET profile_key=?, track=?, title=?, company=?, location=?, url=?, stage=?,
                       date_applied=?, follow_up_date=?, cv_version=?, contact_person=?, salary_posted=?, notes=?,
                       updated_at=? WHERE id=?""", (*values, now, app_id))
            if old["stage"] != stage:
                conn.execute("INSERT INTO application_events(application_id,from_stage,to_stage,at,user_id) VALUES(?,?,?,?,?)",
                             (app_id, old["stage"], stage, now, user["id"]))
        else:
            cur = conn.execute(
                """INSERT INTO applications(profile_key,track,title,company,location,url,stage,date_applied,
                       follow_up_date,cv_version,contact_person,salary_posted,notes,source_label,created_by,
                       created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (*values, "Manual", user["id"], now, now))
            conn.execute("INSERT INTO application_events(application_id,from_stage,to_stage,at,user_id) VALUES(?,?,?,?,?)",
                         (cur.lastrowid, None, stage, now, user["id"]))
        return RedirectResponse(f"/tracker?profile={profile_key}", status_code=303)

    @app.post("/tracker/{app_id}/stage")
    def tracker_stage(app_id: int, stage: str = Form(...), view: str = Form("board"), user=Depends(require_user),
                      conn: sqlite3.Connection = Depends(get_conn)):
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row or stage not in STAGE_KEYS:
            raise HTTPException(404, "application or stage not found")
        if row["stage"] != stage:
            now = utcnow()
            applied = row["date_applied"]
            if stage == "applied" and not applied:
                applied = datetime.now(cfg.tz).strftime("%Y-%m-%d")
            conn.execute("UPDATE applications SET stage=?, date_applied=?, updated_at=? WHERE id=?",
                         (stage, applied, now, app_id))
            conn.execute("INSERT INTO application_events(application_id,from_stage,to_stage,at,user_id) VALUES(?,?,?,?,?)",
                         (app_id, row["stage"], stage, now, user["id"]))
        return RedirectResponse(f"/tracker?profile={row['profile_key']}&view={view}", status_code=303)

    @app.post("/tracker/{app_id}/delete")
    def tracker_delete(app_id: int, user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        row = conn.execute("SELECT profile_key FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "application not found")
        conn.execute("DELETE FROM applications WHERE id=?", (app_id,))
        return RedirectResponse(f"/tracker?profile={row['profile_key']}", status_code=303)

    # ---- couple view --------------------------------------------------
    @app.get("/couple", response_class=HTMLResponse)
    def couple(request: Request, user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        cutoff = to_ts(datetime.now(timezone.utc) - timedelta(days=cfg.scoring.couple_lookback_days))
        good = cfg.scoring.good_match_score
        counts: dict[tuple[str, str], int] = {}
        for pk, p in cfg.profiles.items():
            career = [k for k, t in p.tracks.items() if t.kind == "career"]
            if not career:
                continue
            marks = ",".join("?" * len(career))
            for r in conn.execute(
                    f"""SELECT j.city city, COUNT(*) c FROM evaluations e JOIN jobs j ON j.id=e.job_id
                        WHERE e.profile_key=? AND e.track IN ({marks}) AND e.inbox='onsite' AND e.status='pass'
                          AND e.hidden=0 AND e.user_hidden=0 AND e.final_score>=? AND j.first_seen_at>=?
                          AND j.city IS NOT NULL GROUP BY j.city""", (pk, *career, good, cutoff)):
                counts[(r["city"], pk)] = r["c"]
        table = []
        for mk, market in sorted(cfg.markets.items(), key=lambda kv: kv[1].priority):
            for city in sorted(market.cities, key=lambda c: c.priority):
                per = {pk: counts.get((city.name, pk), 0) for pk in cfg.profiles}
                table.append({"market": mk, "country": market.country, "city": city.name, "enabled": market.enabled,
                              "per": per, "both": market.enabled and all(v > 0 for v in per.values())})
        return page(request, conn, user, "couple.html", table=table, good=good,
                    days=cfg.scoring.couple_lookback_days)

    # ---- company group page (Employer) ----------------------------------
    @app.get("/group/{group_key}", response_class=HTMLResponse)
    def group_page(request: Request, group_key: str, user=Depends(require_user),
                   conn: sqlite3.Connection = Depends(get_conn)):
        group = cfg.company_groups.get(group_key)
        if not group:
            raise HTTPException(404, "unknown company group")
        rows = conn.execute(
            """SELECT e.*, j.title, j.company, j.location_raw, j.city, j.country, j.url, j.first_seen_at, j.salary_text,
                      (SELECT a.id FROM applications a WHERE a.job_id=j.id AND a.profile_key=e.profile_key LIMIT 1) AS app_id
               FROM evaluations e JOIN jobs j ON j.id=e.job_id
               WHERE e.status='group' AND e.group_key=? ORDER BY j.first_seen_at DESC LIMIT 300""", (group_key,)).fetchall()
        buckets = {
            "undecided": [r for r in rows if r["group_match"] == "exact" and not r["group_decision"]],
            "possible": [r for r in rows if r["group_match"] == "possible" and not r["group_decision"]],
            "can_apply": [r for r in rows if r["group_decision"] == "can_apply"],
            "skip": [r for r in rows if r["group_decision"] == "skip"],
        }
        whitelist = conn.execute("SELECT company_norm, created_at FROM company_overrides WHERE group_key=? ORDER BY 1",
                                 (group_key,)).fetchall()
        return page(request, conn, user, "group.html", group=group, group_key=group_key, buckets=buckets,
                    whitelist=whitelist)

    @app.post("/eval/{eval_id}/group-decision")
    def group_decision(eval_id: int, decision: str = Form(...), user=Depends(require_user),
                       conn: sqlite3.Connection = Depends(get_conn)):
        ev = eval_or_404(conn, eval_id)
        if ev["status"] != "group" or decision not in ("can_apply", "skip", "reset"):
            raise HTTPException(400, "invalid decision")
        conn.execute("UPDATE evaluations SET group_decision=? WHERE id=?",
                     (None if decision == "reset" else decision, eval_id))
        return RedirectResponse(f"/group/{ev['group_key']}", status_code=303)

    @app.post("/group/{group_key}/not-member")
    def group_not_member(group_key: str, eval_id: int = Form(0), company: str = Form(""), undo: int = Form(0),
                         user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        if group_key not in cfg.company_groups:
            raise HTTPException(404, "unknown company group")
        cnorm = company.strip()
        if eval_id:
            cnorm = eval_or_404(conn, eval_id)["company_norm"]
        if not cnorm:
            raise HTTPException(400, "company missing")
        if undo:
            conn.execute("DELETE FROM company_overrides WHERE group_key=? AND company_norm=?", (group_key, cnorm))
        else:
            conn.execute("INSERT OR REPLACE INTO company_overrides(group_key,company_norm,decision,created_at) VALUES(?,?,?,?)",
                         (group_key, cnorm, "not_member", utcnow()))
        conn.execute("UPDATE jobs SET evaluated_at=NULL WHERE company_norm=?", (cnorm,))
        evaluate_pending(conn, cfg)
        return RedirectResponse(f"/group/{group_key}", status_code=303)

    # ---- watchlist ----------------------------------------------------
    @app.get("/watchlist", response_class=HTMLResponse)
    def watchlist(request: Request, user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        items = [{"item": w, "checked": kv_get(conn, f"watch:{w.name}")} for w in cfg.watchlist]
        return page(request, conn, user, "watchlist.html", items=items)

    @app.post("/watchlist/check")
    def watchlist_check(name: str = Form(...), user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        if name not in {w.name for w in cfg.watchlist}:
            raise HTTPException(404, "unknown watchlist item")
        kv_set(conn, f"watch:{name}", {"at": utcnow(), "by": user["username"]})
        return RedirectResponse("/watchlist", status_code=303)

    # ---- sources ------------------------------------------------------
    @app.get("/sources", response_class=HTMLResponse)
    def sources(request: Request, msg: str = "", user=Depends(require_user), conn: sqlite3.Connection = Depends(get_conn)):
        from ..sources import COLLECTORS
        known = {r["key"]: r for r in conn.execute("SELECT * FROM sources ORDER BY kind, key")}
        feed_rows = []
        for key, col in COLLECTORS.items():
            feed_rows.append({"key": key, "label": col.label, "kind": col.kind, "enabled": cfg.source_enabled(key),
                              "row": known.get(key), "note": col.attribution})
        email_rows = [r for k, r in known.items() if k.startswith("email:")]
        flagged = conn.execute(
            "SELECT * FROM emails WHERE health_flag IS NOT NULL ORDER BY id DESC LIMIT 10").fetchall()
        recent_emails = conn.execute("SELECT * FROM emails ORDER BY id DESC LIMIT 15").fetchall()
        month_calls, month_cost = cost_this_month(conn, cfg)
        last_runs = {t: kv_get(conn, f"last_run:{t}") for t in ("feeds", "email", "grade", "digest", "backup")}
        pending = conn.execute("SELECT ai_status k, COUNT(*) c FROM evaluations WHERE status='pass' GROUP BY ai_status").fetchall()
        return page(request, conn, user, "sources.html", feed_rows=feed_rows, email_rows=email_rows, flagged=flagged,
                    recent_emails=recent_emails, month_calls=month_calls, month_cost=month_cost, msg=msg,
                    last_runs=last_runs, ai_states={r["k"]: r["c"] for r in pending},
                    ai_error=kv_get(conn, "ai:config_error"),
                    capped=kv_get(conn, "ai:capped_on") == datetime.now(cfg.tz).strftime("%Y-%m-%d"))

    @app.post("/sources/run")
    def sources_run(task: str = Form(...), user=Depends(require_user)):
        if task not in ("feeds", "email", "grade", "digest", "backup"):
            raise HTTPException(400, "unknown task")
        run_in_background(cfg, task)
        return RedirectResponse(f"/sources?msg=Started+{task}.+Reload+in+a+minute.", status_code=303)

    return app
