"""Nightly SQLite backup using the online backup API, with retention."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .config import Config


def run_backup(cfg: Config) -> dict:
    backup_dir = cfg.data_path / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(cfg.tz).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"jobradar-{stamp}.db"
    src = sqlite3.connect(str(cfg.db_path))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
        check = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if check != "ok":
        target.unlink(missing_ok=True)
        raise RuntimeError(f"backup integrity check failed: {check}")
    removed = prune(backup_dir, cfg.backup.retention_days)
    return {"file": str(target), "bytes": target.stat().st_size, "removed": removed}


def prune(backup_dir: Path, retention_days: int) -> int:
    cutoff = time.time() - retention_days * 86400
    removed = 0
    for f in backup_dir.glob("jobradar-*.db"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
            removed += 1
    return removed
