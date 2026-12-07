# Job Radar v2

[![CI](https://github.com/Varoek/job-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/Varoek/job-radar/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-HTMX-009688)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57)
![License](https://img.shields.io/badge/license-MIT-green)

> Built for my own remote-job search: I applied to 24 jobs found by v1. v2 is a rebuild for a two-person household.

A private, self-hosted job radar for two people (Varoek and Partner). It collects job posts from
job-alert emails and official public feeds/APIs, filters them with cheap rules, optionally grades the
survivors with an AI model, and shows them in four inboxes with a shared application tracker and a
daily Telegram digest.

It never applies to anything, never scrapes LinkedIn or any job site, and never opens the links found
in emails. Deployment steps are in [DEPLOY_NOTES.md](DEPLOY_NOTES.md). Build/test state is in
[STATUS.md](STATUS.md).

## What you get

| Page | Path | What it does |
|---|---|---|
| Inboxes | `/inbox/{partner\|varoek}/{remote\|onsite}` | Four inboxes. Hybrid counts as on-site. Career / Side-income tabs, sort by score or date, filters by country, city, source. Views: Active, Hidden / low score, Dropped (with the rule reason). Thumbs up/down, hide, save to tracker, CV prompt. |
| Tracker | `/tracker` | Board (Saved, Applied, Screening, Interview, Offer, Rejected, Withdrawn, No response) and table view. Add from an inbox or by hand. Follow-up date, CV version, contact, salary, notes. |
| Couple | `/couple` | Per target city: good on-site matches for Partner, for Varoek, and whether both have one. |
| Employer Group | `/group/employer` | Jobs at Partner's employer group. Never in her inbox or Telegram. She marks each "Can apply" or "Skip"; possible false matches get a "Not employer group" button. |
| Watchlist | `/watchlist` | Login-only platforms checked by hand, with a "last checked" stamp. |
| Sources | `/sources` | Every feed and email parser: last run, jobs found, errors, health flag, AI calls and estimated cost, manual "run now" buttons. |

Two accounts (`varoek`, `partner`). Both see everything; each lands on their own inbox after login.
A profile switched off in `config.yaml` has no login, inbox, grading, digest or Gmail label.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    G[Gmail over IMAP, read-only<br/>labels partner / varoek / INBOX]
    F[RSS feeds and JSON APIs<br/>WWR, Remotive, Remote OK, Jobicy,<br/>Himalayas, ProBlogger, Adzuna ...]
  end
  G --> P[emailparsers/<br/>linkedin, seekfamily, indeed, generic]
  F --> C[sources/<br/>rss, json_apis, adzuna]
  P --> I[ingest.py<br/>normalise, market match, de-duplicate]
  C --> I
  I --> DB[(SQLite, WAL<br/>/data/jobradar.db)]
  DB --> R[rules.py<br/>per profile and track]
  R -->|pass| A[grader.py<br/>OpenRouter, strict JSON,<br/>daily cap, cost log]
  R -->|company group| GP[Employer Group page]
  R -->|drop| DB
  A --> DB
  A -. failed or capped .-> RS[rule score stays]
  CFG[config.yaml + .env] --> R
  CFG --> A
  DB --> W[web/main.py<br/>FastAPI + Jinja2 + HTMX]
  DB --> T[digest.py<br/>Telegram, two chats]
  DB --> B[backup.py<br/>nightly, retention]
  S[scheduler.py<br/>APScheduler, in-process] --> G
  S --> F
  S --> T
  S --> B
```

One container, one process, one worker. The scheduler runs inside the web process, so there is no host
cron. Every scheduled task can also be run by hand with `python -m app run <task>`.

Stack: Python 3.12, FastAPI, Jinja2, HTMX (vendored), Pico CSS (vendored) plus `app/web/static/app.css`.
No frontend build step. 13 runtime dependencies (`requirements.txt`).

## Repository layout

```
app/
  __main__.py        command line (serve, init, run, set-password, ingest-eml, ...)
  config.py          config.yaml loading and validation (pydantic)
  db.py, schema.sql  SQLite connection, schema, data-volume marker check
  security.py        password hashing (argon2), sessions, CSRF token
  models.py          RawJob / ParseResult passed from collectors and parsers
  textutil.py        normalising, salary parsing, work mode, market match, remote eligibility
  companymatch.py    token-level company-group matching (Employer)
  ingest.py          store jobs, de-duplicate across sources
  rules.py           rule filter and rule score
  grader.py          AI grading, schema validation, retry, cap, cost log
  pii.py             strips names, phones, emails, addresses before anything goes to the model
  imap_ingest.py     IMAP fetch, profile detection, health flag
  emailparsers/      one module per sender + generic fallback
  sources/           one collector per feed/API
  digest.py          Telegram digest and operator alerts
  telegram.py        Bot API call
  backup.py          nightly backup with retention
  pipeline.py        task runner and lock
  scheduler.py       schedule
  web/               routes, templates, static files
config/
  config.example.yaml   every preference, commented
  cv/                   CV placeholders (plain text / Markdown)
scripts/             backup.sh, restore.sh, sanitize_eml.py
tests/               pytest suite and fixtures (emails, feeds)
```

## Data model

| Table | Purpose | Key columns |
|---|---|---|
| `users`, `sessions` | Login | username, password_hash, profile_key; session token hash, CSRF token, expiry |
| `sources`, `source_runs` | One row per feed and per email parser; one row per run | key, kind, last_run_at, last_ok_at, last_error, consecutive_failures, health |
| `emails` | Every processed alert email | message_id (unique), folder, profile_key, parser, link_count, jobs_extracted, health_flag, raw_path |
| `jobs` | One row per distinct job | canonical key (normalised title + company + city), title, company, location, market, city, country, work_mode, description, salary fields, thin_data, posted_at, first_seen_at |
| `job_sightings` | Where and when a job was seen | job_id, source key, external_id, url, hint_profile |
| `evaluations` | One row per job x profile x track | status (pass / drop / group), inbox, rule_score, rule_reasons, ai_status, ai_score, final_score, role_family, remote_eligible, below_minimum, gap_pct, hidden, visa_flags, reason, red_flags, best_cv_version, group_key, group_match, group_decision, digested_at |
| `ai_calls` | One row per model call | model, prompt/completion tokens, estimated cost, status, attempt, error |
| `feedback` | Thumbs | evaluation_id, user_id, vote |
| `applications`, `application_events` | Tracker and its stage history | profile, title, company, stage, date_applied, follow_up_date, cv_version, contact_person, salary_posted, notes |
| `company_overrides` | "Not employer group" whitelist | group_key, company_norm |
| `digests` | Every Telegram message sent | profile, kind (daily / weekly_nothing / alert), ok, error |
| `kv` | Small state | IMAP last UID per folder, last run per task, watchlist stamps |

Preferences are not in the database. They are in `config.yaml`; CV texts are files under `config/cv/`.

## How scoring works

### Step 1: rule filter (`app/rules.py`), free

For each job, each profile and each track (Career, Side):

1. **Plausible?** At least one `role_families` keyword must match the title or, failing that, the
   description. No match means no row at all for that profile.
2. **Drop** (kept, visible under "Dropped" with the reason) when:
   - the title contains a `blocked_keywords` entry;
   - it is older than `rules.freshness_days_onsite` (7) or `rules.freshness_days_remote` (3);
   - on-site/hybrid: the location is not one of the track's target cities, or the market is disabled;
   - remote: the region or text says it is not workable from Indonesia
     (`rules.remote_block_patterns`, e.g. "US only", "must reside in ...").
3. **Company group:** if the company matches a `company_groups` entry that applies to this profile,
   the job goes to the group page instead of the inbox (status `group`), as an `exact` or a
   `possible` match. Matching is by whole word: "India" is only a *possible* match for "Employer".
4. **Salary:** a stated salary is converted to a monthly figure and compared with the walk-away
   minimum for that market. Missing salary never lowers the score. Below minimum = flagged;
   more than `rules.below_min_hide_gap_pct` (30 %) below = moved to "Hidden".
5. **Rule score (0-100):**

   | Part | Points |
   |---|---|
   | Keyword in title, primary family | 70 |
   | Keyword in title, secondary family | 58 |
   | Keyword only in description, primary / secondary | 45 / 38 |
   | Position of the family in the list (first is best) | +8, +6, +4, +2, 0 |
   | Market priority 1 / 2 / other (on-site) | +5 / +3 / +1 |
   | Posted within 2 days | +4 |
   | Stated salary meets the minimum | +5 |
   | Stated salary below the minimum | -10 |
   | Remote and clearly open to Indonesia / worldwide | +3 |
   | Remote, eligibility unknown | -5 |

### Step 2: AI grade (`app/grader.py`), paid, capped

Only jobs that passed step 1 are sent, best rule score first, and only if:

- `ai.enabled` is true and `OPENROUTER_API_KEY` is set;
- rule score >= `ai.min_rule_score` (40);
- the job has a real description, unless `ai.grade_thin_jobs` is true (default false: title-only
  email jobs keep their rule score);
- today's calls (retries included) are below `ai.daily_cap_calls` (60) and this run is below
  `ai.max_calls_per_run` (30).

The model receives the job text and the profile summary / CV with names, phones, emails, addresses
and the `pii.extra_terms` removed. It must answer with one JSON object: score, work_mode, city,
country, remote_eligible_from_indonesia, seniority_match, role_family, salary fields, below_minimum,
visa_flags, reason, red_flags, best_cv_version. The answer is validated; a bad answer is retried up
to `ai.max_retries` times; if it still fails, or the cap is hit, **the job keeps its rule score**.
Every call is logged with tokens and an estimated cost.

`final_score` = AI score when graded, otherwise rule score.

### Where the thresholds apply

| Setting | Default | Effect |
|---|---|---|
| `scoring.inbox_min_score` | 35 | below: listed under "Hidden / low score" |
| `digest.min_score` | 50 | minimum to appear in Telegram |
| `scoring.good_match_score` | 60 | "good match" on the Couple page |

## Sources

Feeds/APIs (remote jobs): We Work Remotely, Remotive, Remote OK, Jobicy, Himalayas, ProBlogger are on
by default. Arbeitnow, Working Nomads, custom RSS and Adzuna are present but off; see the comments in
`config.example.yaml`. Each source links back to the original posting, which is what the providers ask.

Email parsers:

| Parser | State |
|---|---|
| LinkedIn job alerts | Tested on one real alert digest (direct delivery). Auto-forwarded copy: synthetic fixture only. |
| JobStreet (Indonesia) | Tested on one real recommendation email. |
| Indeed | Tested on one real alert. |
| SEEK (Australia) | Untested: shares the JobStreet layout, synthetic fixture only. |
| Glints, Kalibrr, MyCareersFuture, anything else | Generic fallback (job links + titles). It flags the source on the Sources page so you know to send a sample. |

Email jobs are "thin": an alert carries title, company, city and a link, not the full post. The app
does not fetch the post. Expect on-site scores to come mostly from the title.

## Command line

Inside the container: `docker compose exec jobradar python -m app <command>`

| Command | Purpose |
|---|---|
| `check-config` | Validate `config.yaml`, print a summary |
| `init` | Create the database and the users |
| `set-password USER` | Set or replace a password (prompts) |
| `run feeds [--only KEY]` | Fetch feeds/APIs now, then evaluate and grade |
| `run email` | Fetch the mailbox now, then evaluate and grade |
| `run evaluate` / `run grade` | Rule filter / AI grading only |
| `run digest [--force]` | Send the Telegram digest now |
| `run alerts` | Send pending operator alerts |
| `run backup` | Back up now |
| `reevaluate` | Re-run the rules on all stored jobs after editing `config.yaml` (AI grades are kept) |
| `ingest-eml FILE [--profile P]` | Parse a saved `.eml` exactly like a fetched alert |
| `test-telegram` | Send a test message to every configured chat |

## Tests

```
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

No test touches the network: feeds, the model and Telegram are replaced by recorded fixtures. Real
email samples under `tests/fixtures/emails/*_real.eml` were sanitised with `scripts/sanitize_eml.py`
(recipient and tracking tokens removed). To add a sample for a new sender:

```
python scripts/sanitize_eml.py original.eml tests/fixtures/emails/<sender>_alert_real.eml
```

## Privacy notes

- Local only: `https://jobradar.datanest.my.id` through Nginx Proxy Manager, resolved by Pi-hole and
  reachable remotely only over Tailscale. Not in the Cloudflare tunnel, no router port forward.
- A profile can be switched off with `profiles.<name>.enabled: false` (e.g. start with Varoek only).
- Partner's digest defaults to `discreet: spoiler`: silent notification, the preview shows only
  "Your daily update: N new matches", titles and companies are hidden until tapped.
  `summary_only` sends just the count and a link.
- Names, contact details and the employer names in `pii.extra_terms` are stripped before any text
  goes to the model. The CV tailoring prompt is built locally and pasted into Claude by hand; it is
  never sent anywhere by the app.
- The mailbox is opened read-only; nothing is marked read, moved or deleted.
