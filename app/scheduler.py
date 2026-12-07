"""In-process scheduler (APScheduler). One container, one worker, no host cron."""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import Config
from .pipeline import run_task

log = logging.getLogger("jobradar")


def _safe(cfg: Config, task: str):
    def job() -> None:
        try:
            run_task(cfg, task)
        except Exception:  # noqa: BLE001 - a failed run must not kill the scheduler
            log.exception("scheduled task %s failed", task)
    return job


def start_scheduler(cfg: Config) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=cfg.tz, job_defaults={"coalesce": True, "max_instances": 1,
                                                               "misfire_grace_time": 3600})
    for i, hhmm in enumerate(cfg.schedule.feeds_times):
        h, m = hhmm.split(":")
        sched.add_job(_safe(cfg, "feeds"), CronTrigger(hour=int(h), minute=int(m)), id=f"feeds-{i}")
    if cfg.email.enabled:
        sched.add_job(_safe(cfg, "email"), IntervalTrigger(minutes=cfg.schedule.email_every_minutes), id="email")
    h, m = cfg.schedule.digest_time.split(":")
    sched.add_job(_safe(cfg, "digest"), CronTrigger(hour=int(h), minute=int(m)), id="digest")
    h, m = cfg.schedule.backup_time.split(":")
    sched.add_job(_safe(cfg, "backup"), CronTrigger(hour=int(h), minute=int(m)), id="backup")
    sched.start()
    log.info("scheduler started: %s", [f"{j.id} -> {j.trigger}" for j in sched.get_jobs()])
    return sched
