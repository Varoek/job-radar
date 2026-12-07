"""Task entry points used by the scheduler, the CLI and the web UI buttons."""
from __future__ import annotations

import logging
import threading
from typing import Optional

from . import backup as backup_mod
from .config import Config
from .db import kv_set, session, utcnow
from .digest import send_alerts, send_digests
from .grader import grade_pending
from .imap_ingest import cleanup_raw, ensure_parser_sources, fetch_and_process
from .rules import evaluate_pending
from .sources import run_collectors

log = logging.getLogger("jobradar")
_lock = threading.Lock()

TASKS = ("feeds", "email", "evaluate", "grade", "digest", "alerts", "backup", "all")


def _evaluate_and_grade(cfg: Config) -> dict:
    out: dict = {}
    with session(cfg.db_path) as conn:
        out["evaluate"] = evaluate_pending(conn, cfg)
    with session(cfg.db_path) as conn:
        out["grade"] = grade_pending(conn, cfg)
    with session(cfg.db_path) as conn:
        out["alerts"] = send_alerts(conn, cfg)
    return out


def run_task(cfg: Config, task: str, only: Optional[str] = None, force: bool = False) -> dict:
    """Run one task. A lock keeps scheduled and manual runs from overlapping."""
    if task not in TASKS:
        raise ValueError(f"unknown task '{task}', expected one of {TASKS}")
    with _lock:
        out: dict = {"task": task, "started": utcnow()}
        if task in ("feeds", "all"):
            with session(cfg.db_path) as conn:
                out["feeds"] = run_collectors(conn, cfg, only=only)
        if task in ("email", "all"):
            with session(cfg.db_path) as conn:
                out["email"] = fetch_and_process(conn, cfg)
            out["raw_removed"] = cleanup_raw(cfg)
        if task in ("feeds", "email", "evaluate", "grade", "all"):
            out.update(_evaluate_and_grade(cfg))
        if task == "alerts":
            with session(cfg.db_path) as conn:
                out["alerts"] = send_alerts(conn, cfg)
        if task == "digest":
            with session(cfg.db_path) as conn:
                out["digest"] = send_digests(conn, cfg, force=force)
        if task == "backup":
            out["backup"] = backup_mod.run_backup(cfg)
        with session(cfg.db_path) as conn:
            kv_set(conn, f"last_run:{task}", {"at": utcnow(), "summary": _summary(out)})
        log.info("task %s done: %s", task, _summary(out))
        return out


def _summary(out: dict) -> str:
    parts = []
    if "feeds" in out:
        new = sum(v["new"] for v in out["feeds"].values())
        errs = [k for k, v in out["feeds"].items() if v["error"]]
        parts.append(f"feeds: {new} new" + (f", errors: {', '.join(errs)}" if errs else ""))
    if "email" in out:
        e = out["email"]
        parts.append(f"email: {e['emails']} mails, {e['new']} new jobs" + (f", errors: {e['errors']}" if e["errors"] else ""))
    if "evaluate" in out:
        ev = out["evaluate"]
        parts.append(f"rules: {ev['pass']} pass / {ev['drop']} drop / {ev['group']} group")
    if "grade" in out:
        g = out["grade"]
        parts.append("ai: disabled or no key" if g["disabled"] else
                     f"ai: {g['graded']} graded, {g['failed']} failed" + (" (cap reached)" if g["capped"] else ""))
    if "digest" in out:
        parts.append(f"digest: {out['digest']}")
    if "backup" in out:
        parts.append(f"backup: {out['backup']['file']}")
    return "; ".join(parts) or "ok"


def run_in_background(cfg: Config, task: str) -> None:
    def _run() -> None:
        try:
            run_task(cfg, task)
        except Exception:  # noqa: BLE001
            log.exception("background task %s failed", task)
    threading.Thread(target=_run, name=f"task-{task}", daemon=True).start()


def bootstrap(cfg: Config) -> None:
    """Things that must exist before the first request."""
    with session(cfg.db_path) as conn:
        ensure_parser_sources(conn)
