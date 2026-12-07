"""Command line: python -m app <command>

  serve                       start the web app (and the scheduler)
  check-config                validate config.yaml and print a summary
  init                        create the database and the users from .env passwords
  set-password USER           set/replace a user's password (prompts)
  run TASK [--only SOURCE]    feeds | email | evaluate | grade | digest | alerts | backup | all
  reevaluate                  re-run the rule filter on all stored jobs (after editing config.yaml)
  ingest-eml FILE [--profile] parse a saved .eml file exactly like a fetched alert
  test-telegram               send a test message to every configured chat
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys

from . import telegram
from .config import load_config
from .db import check_data_dir, init_db, session
from .pipeline import TASKS, bootstrap, run_task
from .security import ensure_users, set_password


def _setup(require_marker: bool = True):
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    check_data_dir(cfg.data_path, cfg.app.require_data_marker and require_marker)
    init_db(cfg.db_path)
    bootstrap(cfg)
    return cfg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("check-config")
    sub.add_parser("init")
    sp = sub.add_parser("set-password")
    sp.add_argument("username")
    rp = sub.add_parser("run")
    rp.add_argument("task", choices=TASKS)
    rp.add_argument("--only", default=None, help="run a single feed/API source by key")
    rp.add_argument("--force", action="store_true", help="digest: send even if already sent today")
    sub.add_parser("reevaluate")
    ip = sub.add_parser("ingest-eml")
    ip.add_argument("file")
    ip.add_argument("--profile", default=None)
    sub.add_parser("test-telegram")
    args = ap.parse_args(argv)

    if args.cmd == "check-config":
        cfg = load_config()
        print(f"config OK: {len(cfg.profiles)} profiles, {len(cfg.enabled_markets())} enabled markets, "
              f"{sum(1 for k in cfg.sources if cfg.source_enabled(k))} enabled sources, "
              f"email {'on' if cfg.email.enabled else 'off'}, AI model {cfg.ai.model}, port {cfg.app.port}")
        print(f"profiles on: {', '.join(cfg.profiles)}"
              + (f"; switched off: {', '.join(cfg.disabled_profiles)}" if cfg.disabled_profiles else ""))
        return 0

    cfg = _setup()
    if args.cmd == "serve":
        import uvicorn
        from .web.main import create_app
        uvicorn.run(create_app(cfg), host=cfg.app.host, port=cfg.app.port, log_level="info", proxy_headers=True)
    elif args.cmd == "init":
        with session(cfg.db_path) as conn:
            created = ensure_users(conn, cfg)
        print(f"database ready at {cfg.db_path}; users created: {created or 'none (already exist or no password env)'}")
    elif args.cmd == "set-password":
        pw = os.environ.get("NEW_PASSWORD") or getpass.getpass(f"New password for {args.username}: ")
        with session(cfg.db_path) as conn:
            set_password(conn, cfg, args.username, pw)
        print(f"password set for {args.username}")
    elif args.cmd == "run":
        out = run_task(cfg, args.task, only=args.only, force=args.force)
        print(json.dumps(out, indent=2, default=str))
    elif args.cmd == "reevaluate":
        from .rules import reevaluate_all
        with session(cfg.db_path) as conn:
            print(json.dumps(reevaluate_all(conn, cfg)))
    elif args.cmd == "ingest-eml":
        from .imap_ingest import process_raw
        with open(args.file, "rb") as fh:
            raw = fh.read()
        with session(cfg.db_path) as conn:
            out = process_raw(conn, cfg, raw, folder="manual", folder_profile=args.profile)
        print(json.dumps(out, indent=2, default=str))
        print(json.dumps(run_task(cfg, "evaluate"), indent=2, default=str))
    elif args.cmd == "test-telegram":
        for key, profile in cfg.profiles.items():
            ok, err = telegram.send(telegram.chat_id_for(profile.telegram_chat_env),
                                    f"Job Radar test message for {profile.display_name}.",
                                    silent=profile.discreet != "off")
            print(f"{key}: {'OK' if ok else 'FAILED - ' + err}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
